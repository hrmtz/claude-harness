#!/usr/bin/env python3
"""Tests for the Codex versioning autorun hook."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


HERE = Path(__file__).resolve().parent
HOOK = HERE.parent / "hooks" / "versioning_autorun.py"


class TestVersioningAutorun(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="versioning_autorun_"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def make_repo(self, subject: str) -> Path:
        repo = self.tmp / "repo"
        repo.mkdir()
        subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
        subprocess.run(["git", "branch", "-M", "main"], cwd=repo, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "test@example.invalid"], cwd=repo, check=True)
        subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo, check=True)
        (repo / "README.md").write_text("seed\n")
        subprocess.run(["git", "add", "README.md"], cwd=repo, check=True)
        env = dict(os.environ, GIT_AUTHOR_DATE="2026-01-01T00:00:00+0000", GIT_COMMITTER_DATE="2026-01-01T00:00:00+0000")
        subprocess.run(["git", "commit", "--no-verify", "-m", "initial"], cwd=repo, check=True, capture_output=True, env=env)
        subprocess.run(["git", "tag", "-a", "v1.0.0", "-m", "v1.0.0"], cwd=repo, check=True, capture_output=True)
        (repo / "change.txt").write_text("x\n")
        subprocess.run(["git", "add", "change.txt"], cwd=repo, check=True)
        env = dict(os.environ, GIT_AUTHOR_DATE="2026-01-02T00:00:00+0000", GIT_COMMITTER_DATE="2026-01-02T00:00:00+0000")
        subprocess.run(["git", "commit", "--no-verify", "-m", subject], cwd=repo, check=True, capture_output=True, env=env)
        # The hook releases what origin/main holds after the push.
        origin = self.tmp / "origin.git"
        subprocess.run(["git", "init", "--bare", "-b", "main", str(origin)], check=True, capture_output=True)
        subprocess.run(["git", "remote", "add", "origin", str(origin)], cwd=repo, check=True)
        self.push_output = subprocess.run(
            ["git", "push", "origin", "main"], cwd=repo, check=True, capture_output=True, text=True
        ).stderr
        return repo

    def git(self, repo: Path, *args: str) -> str:
        return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()

    def run_hook(self, repo: Path, command: str = "git push origin main", output: str | None = None,
                 **chassis: str):
        payload = {
            "tool_name": "Bash",
            "tool_input": {"command": command},
            "tool_response": {"stdout": "", "stderr": self.push_output if output is None else output},
            "cwd": str(repo),
            "transcript_path": str(repo / "session.jsonl"),
        }
        env = dict(os.environ, HARNESS_VERSIONING_AUTORUN="1", HARNESS_VERSIONING_DRYRUN="1")
        for name in ("HARNESS_CHASSIS", "PLUGIN_ROOT"):
            env.pop(name, None)
        env.update(chassis or {"HARNESS_CHASSIS": "codex"})
        return subprocess.run(
            ["python3", str(HOOK)],
            cwd=repo,
            input=json.dumps(payload),
            text=True,
            capture_output=True,
            check=True,
            env=env,
        )

    def test_docs_only_push_noops(self):
        repo = self.make_repo("docs: update release note")
        result = self.run_hook(repo)
        self.assertEqual(result.stdout.strip(), "")
        self.assertIn("docs-only push", result.stderr)
        self.assertEqual(subprocess.run(["git", "tag", "--list", "v1.0.1"], cwd=repo, capture_output=True, text=True).stdout.strip(), "")

    def test_feat_push_proposes_minor_bump(self):
        repo = self.make_repo("feat: add release automation")
        result = self.run_hook(repo)
        self.assertIn("v1.1.0", result.stderr)
        self.assertIn("v1.1.0", result.stdout)
        self.assertIn("automated release", result.stdout)

    def test_push_from_feature_checkout_targets_pushed_main(self):
        # `git push origin main` while a feature branch is checked out must
        # release origin/main, never the feature HEAD.
        repo = self.make_repo("feat: add release automation")
        pushed = self.git(repo, "rev-parse", "origin/main")
        self.git(repo, "switch", "-q", "-c", "feature")
        (repo / "feature.txt").write_text("f\n")
        self.git(repo, "add", "feature.txt")
        self.git(repo, "-c", "core.hooksPath=/dev/null", "commit", "-q", "-m", "fix: feature-only work")
        self.assertNotEqual(self.git(repo, "rev-parse", "HEAD"), pushed)
        result = self.run_hook(repo)
        self.assertIn(f"at {pushed[:12]}", result.stderr)
        self.assertIn("v1.1.0", result.stderr)  # feat on main, not the feature's fix
        self.assertNotIn("feature-only work", result.stdout)

    def test_real_tag_lands_on_pushed_main(self):
        repo = self.make_repo("feat: add release automation")
        pushed = self.git(repo, "rev-parse", "origin/main")
        self.git(repo, "switch", "-q", "-c", "feature")
        (repo / "feature.txt").write_text("f\n")
        self.git(repo, "add", "feature.txt")
        self.git(repo, "-c", "core.hooksPath=/dev/null", "commit", "-q", "-m", "fix: feature-only work")
        # PATH with git only: no gh, so no GitHub Release call leaves the test.
        bin_dir = self.tmp / "git-only"
        bin_dir.mkdir()
        (bin_dir / "git").symlink_to(shutil.which("git"))
        payload = {"tool_name": "Bash", "tool_input": {"command": "git push origin main"},
                   "tool_response": {"stderr": self.push_output}, "cwd": str(repo)}
        env = dict(os.environ, HARNESS_CHASSIS="codex", HARNESS_VERSIONING_AUTORUN="1", PATH=str(bin_dir))
        env.pop("HARNESS_VERSIONING_DRYRUN", None)
        subprocess.run([sys.executable, str(HOOK)], cwd=repo, input=json.dumps(payload),
                       text=True, capture_output=True, check=True, env=env)
        self.assertEqual(self.git(repo, "rev-parse", "v1.1.0^{commit}"), pushed)
        self.assertEqual(self.git(self.tmp / "origin.git", "rev-parse", "v1.1.0^{commit}"), pushed)

    def test_narrow_fetch_refspec_still_finds_pushed_main(self):
        # remote.origin.fetch tracking another branch leaves origin/main stale.
        repo = self.make_repo("feat: add release automation")
        self.git(repo, "config", "remote.origin.fetch", "+refs/heads/other:refs/remotes/origin/other")
        stale = self.git(repo, "rev-parse", "HEAD~1")
        self.git(repo, "update-ref", "refs/remotes/origin/main", stale)
        pushed = self.git(repo, "ls-remote", "origin", "refs/heads/main").split()[0]
        result = self.run_hook(repo)
        self.assertIn(f"at {pushed[:12]}", result.stderr)
        self.assertIn("v1.1.0", result.stderr)

    def test_push_url_is_where_the_tip_is_read(self):
        # remote.origin.pushurl differs from the fetch URL: the push went there.
        repo = self.make_repo("feat: add release automation")
        pushed_to = self.tmp / "push.git"
        subprocess.run(["git", "init", "--bare", "-b", "main", str(pushed_to)], check=True, capture_output=True)
        self.git(repo, "config", "remote.origin.pushurl", str(pushed_to))
        (repo / "more.txt").write_text("m\n")
        self.git(repo, "add", "more.txt")
        self.git(repo, "-c", "core.hooksPath=/dev/null", "commit", "-q", "-m", "fix: only on push url")
        self.push_output = subprocess.run(["git", "push", "origin", "main"], cwd=repo, check=True,
                                          capture_output=True, text=True).stderr
        pushed = self.git(repo, "rev-parse", "HEAD")
        self.assertNotEqual(self.git(repo, "ls-remote", "origin", "refs/heads/main").split()[0], pushed)
        result = self.run_hook(repo)
        self.assertIn(f"at {pushed[:12]}", result.stderr)

    def test_push_that_did_not_update_main_noops(self):
        repo = self.make_repo("feat: add release automation")
        tip = self.git(repo, "rev-parse", "HEAD")
        to = f"To {self.tmp / 'origin.git'}"
        cases = {
            "dry run": ("git push --dry-run origin main", self.push_output),
            "short dry run": ("git push -n origin main", self.push_output),
            "other branch from main": ("git push origin feature",
                                       f"{to}\n * [new branch]      feature -> feature"),
            "up to date": ("git push origin main", "Everything up-to-date"),
            "rejected": ("git push origin main", f"{to}\n ! [rejected]        main -> main (fetch first)"),
            "quiet": ("git push -q origin main", ""),
            "no destination line": ("git push origin main", f" * [new branch]      main -> main"),
            "another remote": ("git push backup main",
                               f"To /elsewhere/backup.git\n * [new branch]      main -> main"),
            "other sha": ("git push origin main", f"{to}\n   1111111..2222222  main -> main"),
        }
        for name, (command, output) in cases.items():
            with self.subTest(name):
                result = self.run_hook(repo, command=command, output=output)
                self.assertNotIn("bump after push", result.stderr)
        self.assertIn(f"at {tip[:12]}", self.run_hook(repo).stderr)  # the real output still works

    def test_remote_advanced_after_new_branch_push_noops(self):
        # "[new branch]" names no SHA: the remote tip must equal the local source.
        repo = self.make_repo("feat: add release automation")
        other = self.tmp / "other"
        subprocess.run(["git", "clone", "-q", str(self.tmp / "origin.git"), str(other)], check=True)
        (other / "o.txt").write_text("o\n")
        for args in (["add", "o.txt"],
                     ["-c", "core.hooksPath=/dev/null", "-c", "user.email=o@example.invalid",
                      "-c", "user.name=O", "commit", "-q", "-m", "feat: someone else"],
                     ["push", "-q"]):
            subprocess.run(["git", *args], cwd=other, check=True, capture_output=True)
        result = self.run_hook(repo)
        self.assertNotIn("bump after push", result.stderr)

    def test_credential_push_url_never_reaches_argv(self):
        repo = self.make_repo("feat: add release automation")
        self.git(repo, "config", "remote.origin.pushurl", "https://user:s3cret@example.invalid/r.git")
        output = "To https://example.invalid/r.git\n * [new branch]      main -> main"
        bin_dir = self.tmp / "spy"
        bin_dir.mkdir()
        log = self.tmp / "git-argv.log"
        (bin_dir / "git").write_text(f'#!/bin/sh\necho "$*" >>"{log}"\nexec {shutil.which("git")} "$@"\n')
        (bin_dir / "git").chmod(0o755)
        payload = {"tool_name": "Bash", "tool_input": {"command": "git push origin main"},
                   "tool_response": {"stderr": output}, "cwd": str(repo)}
        env = dict(os.environ, HARNESS_CHASSIS="codex", HARNESS_VERSIONING_AUTORUN="1",
                   HARNESS_VERSIONING_DRYRUN="1", PATH=f"{bin_dir}:{os.environ['PATH']}")
        subprocess.run([sys.executable, str(HOOK)], cwd=repo, input=json.dumps(payload),
                       text=True, capture_output=True, check=True, env=env)
        self.assertNotIn("s3cret", log.read_text() if log.exists() else "")

    def test_push_url_with_spaces_is_matched(self):
        repo = self.make_repo("feat: add release automation")
        spaced = self.tmp / "with space.git"
        subprocess.run(["git", "init", "--bare", "-b", "main", str(spaced)], check=True, capture_output=True)
        self.git(repo, "remote", "set-url", "origin", str(spaced))
        out = subprocess.run(["git", "push", "origin", "main"], cwd=repo, check=True,
                             capture_output=True, text=True).stderr
        self.assertIn("with space", out)
        result = self.run_hook(repo, output=out)
        self.assertIn("bump after push", result.stderr)

    def test_porcelain_push_output_releases(self):
        repo = self.make_repo("feat: add release automation")
        (repo / "p.txt").write_text("p\n")
        self.git(repo, "add", "p.txt")
        self.git(repo, "-c", "core.hooksPath=/dev/null", "commit", "-q", "-m", "fix: porcelain")
        out = subprocess.run(["git", "push", "--porcelain", "origin", "main"], cwd=repo,
                             check=True, capture_output=True, text=True)
        pushed = self.git(repo, "rev-parse", "HEAD")
        result = self.run_hook(repo, command="git push --porcelain origin main",
                               output=out.stdout + out.stderr)
        self.assertIn(f"at {pushed[:12]}", result.stderr)

    def load_hook(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("versioning_autorun_hook", HOOK)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module  # dataclasses look the module up by name
        spec.loader.exec_module(module)
        return module

    def test_scp_like_push_url_matches_git_output(self):
        # git prints `git@github.com:org/repo.git` as `To github.com:org/repo.git`.
        hook = self.load_hook()
        out = "To github.com:org/repo.git\n   1234567..89abcde  main -> main"
        for url in ("git@github.com:org/repo.git", "github.com:org/repo.git"):
            with self.subTest(url):
                self.assertEqual(hook.pushed_update(out, "main", url), ("main", "89abcde"))
        self.assertIsNone(hook.pushed_update(out, "main", "git@github.com:org/other.git"))

    def test_ssh_alias_resolves_to_the_api_host(self):
        hook = self.load_hook()
        aliases = {"github-work": "github.com"}
        resolve = lambda h: aliases.get(h, h)  # noqa: E731
        self.assertEqual(hook.gh_repo("git@github-work:org/repo.git", resolve), "github.com/org/repo")
        self.assertEqual(hook.gh_repo("ssh://git@github-work/org/repo", resolve), "github.com/org/repo")
        # Only SSH hosts are aliases; an HTTPS host is used as written.
        self.assertEqual(hook.gh_repo("https://github-work/org/repo", resolve), "github-work/org/repo")

    def test_insteadof_applies_once_to_the_push_url(self):
        # pushurl "a:" -> insteadOf -> "b:" -> insteadOf -> elsewhere. The push
        # rewrote once; verifying the rewritten URL would rewrite it again.
        repo = self.make_repo("feat: add release automation")
        origin = self.tmp / "origin.git"
        decoy = self.tmp / "decoy.git"
        subprocess.run(["git", "init", "--bare", "-b", "main", str(decoy)], check=True, capture_output=True)
        self.git(repo, "config", f"url.{origin}.insteadOf", "first:")
        self.git(repo, "config", f"url.{decoy}.insteadOf", str(origin))
        self.git(repo, "config", "remote.origin.pushurl", "first:")
        (repo / "once.txt").write_text("o\n")
        self.git(repo, "add", "once.txt")
        self.git(repo, "-c", "core.hooksPath=/dev/null", "commit", "-q", "-m", "fix: rewritten once")
        out = subprocess.run(["git", "push", "origin", "main"], cwd=repo, check=True,
                             capture_output=True, text=True).stderr
        self.assertIn(f"To {origin}", out)
        pushed = self.git(repo, "rev-parse", "HEAD")
        result = self.run_hook(repo, output=out)
        self.assertIn(f"at {pushed[:12]}", result.stderr)

    def test_several_push_urls_tag_nothing(self):
        # `git push origin <tag>` would reach every push URL; only one was checked.
        repo = self.make_repo("feat: add release automation")
        other = self.tmp / "other.git"
        subprocess.run(["git", "init", "--bare", "-b", "main", str(other)], check=True, capture_output=True)
        self.git(repo, "config", "--add", "remote.origin.pushurl", str(self.tmp / "origin.git"))
        self.git(repo, "config", "--add", "remote.origin.pushurl", str(other))
        result = self.run_hook(repo)
        self.assertNotIn("bump after push", result.stderr)
        self.assertIn("several push URLs", result.stderr)

    def test_translated_push_summary_still_matches(self):
        # Localized git translates "[new branch]" / "(forced update)", not the flags.
        hook = self.load_hook()
        url = "/srv/o.git"
        cases = {
            "new": (f"To {url}\n * [neuer Branch]    main -> main", ("main", "")),
            "forced": (f"To {url}\n + 1234567...89abcde main -> main (Aktualisierung erzwungen)",
                       ("main", "89abcde")),
        }
        for name, (out, want) in cases.items():
            with self.subTest(name):
                self.assertEqual(hook.pushed_update(out, "main", url), want)
        for out in (f"To {url}\n ! [abgewiesen]       main -> main (zuerst holen)",
                    f"To {url}\n = [aktuell]          main -> main"):
            with self.subTest(out):
                self.assertIsNone(hook.pushed_update(out, "main", url))

    def test_release_repo_comes_from_the_push_url(self):
        hook = self.load_hook()
        cases = {
            "git@github.com:org/repo.git": "github.com/org/repo",
            "https://user:tok@github.com/org/repo.git": "github.com/org/repo",
            "ssh://git@ghe.example.invalid:2222/org/repo": "ghe.example.invalid/org/repo",
            "ssh://git@ssh.github.com:443/org/repo.git": "github.com/org/repo",
            "/srv/git/repo.git": None,
            "https://github.com/org/group/repo.git": None,
        }
        for url, want in cases.items():
            with self.subTest(url):
                self.assertEqual(hook.gh_repo(url), want)

    def test_no_release_when_push_url_names_no_github_repo(self):
        # gh would otherwise guess the target from the local remotes.
        repo = self.make_repo("feat: add release automation")
        bin_dir = self.tmp / "gh-spy"
        bin_dir.mkdir()
        log = self.tmp / "gh-argv.log"
        (bin_dir / "git").symlink_to(shutil.which("git"))
        (bin_dir / "gh").write_text(f'#!/bin/sh\necho "$*" >>"{log}"\n')
        (bin_dir / "gh").chmod(0o755)
        payload = {"tool_name": "Bash", "tool_input": {"command": "git push origin main"},
                   "tool_response": {"stderr": self.push_output}, "cwd": str(repo)}
        env = dict(os.environ, HARNESS_CHASSIS="codex", HARNESS_VERSIONING_AUTORUN="1", PATH=str(bin_dir))
        env.pop("HARNESS_VERSIONING_DRYRUN", None)
        result = subprocess.run(["/bin/sh", "-c", f'exec "{sys.executable}" "{HOOK}"'], cwd=repo,
                                input=json.dumps(payload), text=True, capture_output=True, check=True, env=env)
        self.assertIn("v1.1.0", self.git(self.tmp / "origin.git", "tag", "--list").split())
        self.assertFalse(log.exists(), log.read_text() if log.exists() else "")
        self.assertIn("without GitHub Release", result.stderr)

    def test_codex_plugin_host_without_chassis_runs(self):
        repo = self.make_repo("feat: add release automation")
        result = self.run_hook(repo, PLUGIN_ROOT=str(HERE.parent))
        self.assertIn("v1.1.0", result.stdout)

    def test_non_codex_sessions_noop(self):
        # hooks.json is shared with Claude Code, which must never tag on push.
        repo = self.make_repo("feat: add release automation")
        for chassis in ({"HARNESS_CHASSIS": "claude"}, {"HARNESS_CHASSIS": "kimi"},
                        {"CLAUDE_PLUGIN_ROOT": str(HERE.parent)}):
            with self.subTest(chassis=chassis):
                result = self.run_hook(repo, **chassis)
                self.assertEqual(result.stdout, "")
                self.assertEqual(result.stderr, "")



class TestOptInSwitch(TestVersioningAutorun):
    """#773: the hook acts only on HARNESS_VERSIONING_AUTORUN=1 or the HOME marker file."""

    def run_switch(self, value: str | None, marker: str | None):
        repo = self.make_repo("feat: add release automation")
        home = self.tmp / "home"
        enable = home / ".config" / "harness" / "enable"
        enable.mkdir(parents=True)
        path = enable / "versioning_autorun"
        if marker == "file":
            path.write_text("")
        elif marker == "dir":
            path.mkdir()
        elif marker == "dangling":
            path.symlink_to(enable / "missing")
        elif marker == "unreadable":
            path.write_text("")
            path.chmod(0)
        payload = {"tool_name": "Bash", "tool_input": {"command": "git push origin main"},
                   "tool_response": {"stderr": self.push_output}, "cwd": str(repo)}
        env = dict(os.environ, HOME=str(home), HARNESS_CHASSIS="codex", HARNESS_VERSIONING_DRYRUN="1")
        env.pop("PLUGIN_ROOT", None)
        env.pop("HARNESS_VERSIONING_AUTORUN", None)
        if value is not None:
            env["HARNESS_VERSIONING_AUTORUN"] = value
        return subprocess.run([sys.executable, str(HOOK)], cwd=repo, input=json.dumps(payload),
                              text=True, capture_output=True, check=True, env=env)

    def assert_on(self, value, marker):
        result = self.run_switch(value, marker)
        self.assertIn("v1.1.0", result.stdout)

    def assert_off(self, value, marker):
        result = self.run_switch(value, marker)
        self.assertEqual((result.stdout, result.stderr), ("", ""))

    def test_off_by_default(self):
        self.assert_off(None, None)

    def test_on_by_variable(self):
        self.assert_on("1", None)

    def test_on_by_file(self):
        self.assert_on(None, "file")

    def test_zero_forces_off_over_file(self):
        self.assert_off("0", "file")

    def test_other_value_counts_as_unset(self):
        self.assert_off("yes", None)
        shutil.rmtree(self.tmp / "repo")
        shutil.rmtree(self.tmp / "origin.git")
        shutil.rmtree(self.tmp / "home")
        self.assert_on("yes", "file")

    def test_directory_marker_is_off(self):
        self.assert_off(None, "dir")

    def test_dangling_symlink_marker_is_off(self):
        self.assert_off(None, "dangling")

    @unittest.skipIf(os.geteuid() == 0, "root reads any file")
    def test_unreadable_marker_is_off(self):
        self.assert_off(None, "unreadable")


if __name__ == "__main__":
    unittest.main()
