#!/usr/bin/env python3
"""Sync removes only the retired registrations (harness lightening plan, stage 1, narrowed).

Each test names the stage 1 check, the round-5 rule or the protection it covers.
The fixture deploys the real plugin manifests into a scratch HOME; the stage 2
pair is the only thing sync may remove, once no manifest declares it.
"""

from __future__ import annotations

from collections import Counter
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts/lib"))
import hook_wiring_state  # noqa: E402
from isolation import VARS, IsolatedTestCase, assert_inside, scratch_env  # noqa: E402

SESSION_END = (
    "nohup bash $HOME/projects/hippocampus-mcp/scripts/session_end_ingest.sh "
    "</dev/null >/dev/null 2>&1 & disown; exit 0"
)
# Arguments of the external commands below; none may appear in sync output.
SECRET_WORDS = ("--token=SECRET-VALUE-123", "SECRET-VALUE-123", "SECRET-ENV-456",
                "--channel", "ops-room", "/opt/data/x", "curl", "hippocampus-mcp")
MCP_MATCHER = "mcp__.*__(read_file|read_text_file|get_file)$"
# Hooks stage 2 unregisters: sync's hard-coded retirement list.
STAGE2_HOOKS = ("code_review_suggest.sh", "formation_suggest.sh")


def run(*args: str, cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True, timeout=120)
    if result.returncode:
        raise AssertionError(f"{args!r} failed ({result.returncode}):\n{result.stdout}{result.stderr}")
    return result


def triples(hooks: dict) -> Counter:
    return hook_wiring_state._blocks(hooks)


def drop_hooks(plugins: Path, names: tuple[str, ...]) -> int:
    """Remove every registration of the named hooks from the manifests; return how many."""
    dropped = 0
    for path in sorted(plugins.glob("harness-*/hooks/hooks.json")):
        payload = json.loads(path.read_text())
        for event, blocks in payload["hooks"].items():
            for block in blocks:
                keep = [h for h in block["hooks"] if not any(f"/{n}" in h["command"] for n in names)]
                dropped += len(block["hooks"]) - len(keep)
                block["hooks"] = keep
            payload["hooks"][event] = [b for b in blocks if b["hooks"]]
        path.write_text(json.dumps(payload, indent=2))
    return dropped


class SyncRemovalTest(IsolatedTestCase):

    def scratch_env(self) -> dict[str, str]:
        # HOME, CODEX_HOME, KIMI_CODE_HOME and CLAUDE_CONFIG_DIR: never inherited.
        return scratch_env(self.root)

    def inside(self, path: Path) -> Path:
        assert_inside(path, self.root)
        return path

    def setUp(self) -> None:
        super().setUp()  # first: the four locations move into a fresh temporary directory
        self.root = root = self.iso_root
        self.env = self.scratch_env()
        self.home = root / "home"
        self.repo = root / "repo"
        shutil.copytree(ROOT / "plugins", self.repo / "plugins", symlinks=True)
        shutil.copytree(ROOT / "scripts/lib", self.repo / "scripts/lib", symlinks=True)
        for name in ("sync_hooks_to_live.py", "check_hook_wiring_drift.py"):
            shutil.copy2(ROOT / "scripts" / name, self.repo / "scripts" / name)
        self.git("init", "-q")
        self.git("add", ".")
        self.git("-c", "user.name=Harness Test", "-c", "user.email=harness@example.invalid",
                 "-c", "commit.gpgsign=false", "commit", "-qm", "manifest A")
        self.rev_a = self.git("rev-parse", "HEAD").stdout.strip()
        self.live = self.home / ".claude"
        (self.live / "hooks").mkdir(parents=True)
        self.settings = self.live / "settings.json"
        self.record = self.live / hook_wiring_state.RECORD_NAME
        for path in (self.repo, self.live, self.settings, self.record):
            self.inside(path)
        qwen = f"{self.home}/projects/dgx-spark/chichibu/qwen4-auto --hook"
        self.externals = {
            "UserPromptSubmit": [{"matcher": "*", "hooks": [{"type": "command", "command": qwen, "timeout": 3}]}],
            "SessionEnd": [{"hooks": [{"type": "command", "command": SESSION_END}]}],
            "PreToolUse": [{"matcher": "Bash", "hooks": [{
                "type": "command", "command": "/opt/tools/watcher --token=SECRET-VALUE-123 /opt/data/x"}]}],
            "Stop": [{"hooks": [{
                "type": "command", "command": "API_KEY=SECRET-ENV-456 /opt/tools/notify --channel ops-room"}]}],
        }
        self.settings.write_text(json.dumps({"model": "keep", "hooks": self.externals}))
        self.manifest_a = self.manifest_triples()
        self.n = sum(self.manifest_a.values())
        self.sync()
        self.start = self.settings.read_bytes()

    def git(self, *args: str) -> subprocess.CompletedProcess[str]:
        return run("git", *args, cwd=self.repo, env={**self.env, "GIT_CONFIG_GLOBAL": os.devnull})

    def sync(self, *args: str, code: int = 0) -> str:
        result = subprocess.run(["python3", str(self.repo / "scripts/sync_hooks_to_live.py"), *args],
                                cwd=self.repo, env=self.env, capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return result.stdout if code == 0 else result.stderr

    def drift(self) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["python3", str(self.repo / "scripts/check_hook_wiring_drift.py"),
             "--plugins", str(self.repo / "plugins")],
            env=self.env, capture_output=True, text=True,
        )

    def manifests(self) -> list[Path]:
        return sorted(self.repo.glob("plugins/harness-*/hooks/hooks.json"))

    def manifest_triples(self) -> Counter:
        found = Counter()
        for path in self.manifests():
            hooks = json.loads(path.read_text())["hooks"]
            for (event, matcher, command), count in triples(hooks).items():
                expanded = command.replace("${CLAUDE_PLUGIN_ROOT}/hooks/", f"{self.live}/hooks/").replace(
                    "${CLAUDE_PLUGIN_ROOT}/", f"{path.parent.parent}/")
                found[event, matcher, expanded] += count
        return found

    def unregister(self, count: int) -> Counter:
        """Delete count registrations from the manifests, keeping at least one per event."""
        removed = Counter()
        seen = set()
        for path in self.manifests():
            payload = json.loads(path.read_text())
            for event, blocks in payload["hooks"].items():
                for block in blocks:
                    keep = []
                    for hook in block["hooks"]:
                        if event in seen and sum(removed.values()) < count:
                            removed[event, block.get("matcher") or "", hook["command"]] += 1
                        else:
                            keep.append(hook)
                        seen.add(event)
                    block["hooks"] = keep
                payload["hooks"][event] = [b for b in blocks if b["hooks"]]
            path.write_text(json.dumps(payload, indent=2))
        self.assertEqual(sum(removed.values()), count)
        return self.manifest_a - self.manifest_triples()

    def live_hooks(self) -> dict:
        return json.loads(self.settings.read_text())["hooks"]

    def harness_count(self) -> Counter:
        return triples(self.live_hooks()) - triples(self.externals)

    def assert_externals_kept(self) -> None:
        live = triples(self.live_hooks())
        for key, count in triples(self.externals).items():
            self.assertEqual(live[key], count, key)

    def retire(self) -> Counter:
        """Unregister the stage 2 pair, the only registrations sync may remove; return their triples."""
        self.assertEqual(drop_hooks(self.repo / "plugins", STAGE2_HOOKS), 2)
        retired = self.manifest_a - self.manifest_triples()
        self.assertEqual(sum(retired.values()), 2)
        return retired

    def snapshot(self) -> dict:
        """Everything a stopped sync or restore must leave as it was."""
        found = {}
        for path in sorted(self.home.rglob("*")):
            if path.is_symlink():
                found[str(path)] = ("link", os.readlink(path))
            elif path.is_file():
                found[str(path)] = ("file", path.read_bytes(), path.stat().st_ino)
            elif path.is_dir():
                found[str(path)] = ("dir",)
        return found

    def leftovers(self) -> list[Path]:
        return [p for p in self.root.rglob(".*") if p.name.startswith((".harness-sync_", ".settings.json.restore_",
                                                                       f".{hook_wiring_state.RECORD_NAME}.restore_"))]

    def test_check1_retired_registrations_leave_live(self) -> None:
        retired = self.retire()
        self.sync()
        harness = self.harness_count()
        self.assertEqual(sum(harness.values()), self.n - 2)
        self.assertEqual(harness, self.manifest_triples())
        self.assertEqual(max(harness.values()), 1, "duplicate registration")
        self.assertFalse(set(retired) & set(triples(self.live_hooks())))
        checked = self.drift()
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
        self.assertIn("IN SYNC", checked.stdout)
        self.assertNotIn("UNRESOLVED", checked.stdout)

    def test_rule1_nothing_outside_the_retirement_list_is_removed(self) -> None:
        # Whatever the manifests, the record or the arguments say.
        retired = set(self.retire())
        removed = self.unregister(13)
        record = json.loads(self.record.read_text())
        record["registrations"] += [[e, m, c, n] for (e, m, c), n in triples(self.externals).items()]
        self.record.write_text(json.dumps(record))
        self.assertIn("unknown argument '--previous'", self.sync("--previous", "HEAD", code=2))
        self.sync()
        live = triples(self.live_hooks())
        self.assertEqual(self.harness_count(), self.manifest_a - Counter({k: n for k, n in self.manifest_a.items()
                                                                          if k in retired}))
        for key in set(removed) - retired:
            self.assertEqual(live[key], self.manifest_a[key], key)
        self.assert_externals_kept()
        self.assertEqual(self.drift().returncode, 1, "the undeclared registrations are reported")
        # A retired triple that is still declared stays.
        self.git("checkout", "--", "plugins")
        self.sync()
        for key in retired:
            self.assertEqual(triples(self.live_hooks())[key], 1, key)

    def test_check2_revert_restores_the_starting_file(self) -> None:
        record = self.record.read_bytes()
        self.retire()
        self.sync()
        self.git("checkout", "--", "plugins")
        self.sync()
        self.assertEqual(self.settings.read_bytes(), self.start)
        self.assertEqual(self.record.read_bytes(), record)

    def test_check3_named_externals_survive_both_directions(self) -> None:
        def names() -> list[str]:
            return [h["command"] for b in self.live_hooks()["UserPromptSubmit"] + self.live_hooks()["SessionEnd"]
                    for h in b["hooks"] if "qwen4-auto --hook" in h["command"] or "session_end_ingest.sh" in h["command"]]
        before = names()
        self.assertEqual(len(before), 2)
        self.retire()
        self.sync()
        self.assertEqual(names(), before)
        self.assert_externals_kept()
        self.git("checkout", "--", "plugins")
        self.sync()
        self.assertEqual(names(), before)
        self.assert_externals_kept()

    def test_check4_dry_run_lists_each_removed_and_external_registration(self) -> None:
        retired = self.retire()
        output = self.sync("--dry-run")
        self.assertEqual(self.settings.read_bytes(), self.start, "dry-run wrote settings")
        lines = output.splitlines()
        minus = Counter(line for line in lines if line.startswith("  - "))
        self.assertEqual(minus, Counter(f"  - [{e}] matcher={m!r} {c}" for (e, m, c) in retired.elements()))
        self.assertFalse([line for line in lines if line.startswith("  + ")])
        kept = [line for line in lines if line.startswith("  = external ")]
        self.assertEqual(len(kept), sum(triples(self.externals).values()))
        # Every external is listed by event and matcher; only a known shell or interpreter is named.
        for event, blocks in self.externals.items():
            matcher = blocks[0].get("matcher") or ""
            self.assertEqual(sum(f"[{event}] matcher={matcher!r} <command> [" in line for line in kept), 1, event)

    def test_check6_same_command_other_matcher_is_external(self) -> None:
        guard = next(key for key in self.manifest_a
                     if key[0] == "PreToolUse" and "credential_file_read_guard.sh" in key[2])
        external = {"matcher": "Glob", "hooks": [{"type": "command", "command": guard[2]}]}
        for place in ("first", "last"):
            with self.subTest(place=place):
                self.git("checkout", "--", "plugins")
                hooks = json.loads(self.start)["hooks"]
                blocks = hooks["PreToolUse"]
                hooks["PreToolUse"] = [external, *blocks] if place == "first" else [*blocks, external]
                self.settings.write_text(json.dumps({"model": "keep", "hooks": hooks}))
                self.assertIn("  = external [PreToolUse] matcher='Glob' <command> [", self.sync("--dry-run"))
                for step in ("B", "A"):
                    if step == "B":
                        self.retire()
                    else:
                        self.git("checkout", "--", "plugins")
                    self.sync()
                    live = triples(self.live_hooks())
                    self.assertEqual(live["PreToolUse", "Glob", guard[2]], 1, step)
                    self.assertEqual(live[guard], self.manifest_triples()[guard], step)
                    self.assertEqual(sum(self.harness_count().values()) - 1,
                                     sum(self.manifest_triples().values()), step)

    def deploy_b_restore_a_deploy_b(self) -> None:
        saved = self.home / "saved_a"
        self.state_tool("save", str(saved))
        self.retire()
        self.sync()
        self.assertEqual(sum(self.harness_count().values()), self.n - 2)
        restored = self.state_tool("restore", str(saved))
        self.assertIn("restored", restored.stdout)
        self.assertEqual(self.settings.read_bytes(), self.start)
        self.assertEqual(sum(self.harness_count().values()), self.n)
        self.sync()
        self.assertEqual(sum(self.harness_count().values()), self.n - 2)
        self.assertEqual(self.harness_count(), self.manifest_triples())
        self.assert_externals_kept()

    def test_check8_restore_then_deploy_with_record(self) -> None:
        self.assertTrue(self.record.exists())
        self.deploy_b_restore_a_deploy_b()

    def test_check8_restore_then_deploy_without_record(self) -> None:
        self.inside(self.record).unlink()  # A was deployed before sync kept a record
        self.deploy_b_restore_a_deploy_b()
        self.assertTrue(self.record.exists())
        saved_state = json.loads((self.home / "saved_a/state.json").read_text())
        self.assertEqual(saved_state["items"][hook_wiring_state.RECORD_NAME], "absent")

    def test_check9_dry_run_masks_external_arguments(self) -> None:
        self.retire()
        guard = next(key for key in self.manifest_a if "credential_file_read_guard.sh" in key[2])
        hooks = self.live_hooks()
        hooks["PreToolUse"].append({"matcher": "Glob", "hooks": [
            {"type": "command", "command": guard[2] + " --token=SECRET-VALUE-123"},
            {"type": "command", "command": "bash -c 'curl --token=SECRET-VALUE-123 /opt/data/x'"},
            {"type": "command", "command": 'bash "unterminated SECRET-VALUE-123'},
            # A script named like a wrapper must not expose its argument.
            {"type": "command", "command": "bash /opt/jobs/env DISPLAYARG-SECRET"},
            # A command substitution inside an assignment.
            {"type": "command", "command": "TOKEN=$(cat /secret/SUBST-SECRET) /opt/run SUBST-ARG"},
        ]})
        self.settings.write_text(json.dumps({"hooks": hooks}))
        output = self.sync("--dry-run")
        self.assertIn("  = external [PreToolUse] matcher='Glob' bash [2 arguments masked]", output)
        self.assertIn("  = external [PreToolUse] matcher='Glob' <unparsed command>", output)
        for word in (*SECRET_WORDS, "DISPLAYARG-SECRET", "SUBST-SECRET", "SUBST-ARG", "/opt/run", "env [",
                     "qwen4-auto", "session_end_ingest.sh", "watcher", "notify"):
            self.assertNotIn(word, output)
        kept = "\n".join(line for line in output.splitlines() if line.startswith("  = external "))
        self.assertNotIn("--hook", kept)
        self.assertNotIn("disown", kept)
        self.assertNotIn("/dev/null", kept)

    # Rule 2: a read failure, an empty or missing declaration, a missing hooks directory or
    # hooks.json, or a count mismatch stops the sync before anything is written.
    def fault(self, name: str) -> None:
        core, rails = self.repo / "plugins/harness-core/hooks", self.repo / "plugins/harness-rails/hooks"
        if name == "unreadable hooks directory":
            core.chmod(0)
            self.addCleanup(core.chmod, 0o755)
        elif name == "unreadable hooks.json":
            (core / "hooks.json").chmod(0)
            self.addCleanup((core / "hooks.json").chmod, 0o644)
        elif name == "empty object":
            (core / "hooks.json").write_text("{}")
        elif name == "empty hooks":
            (core / "hooks.json").write_text('{"hooks": {}}')
        elif name == "events without hooks":
            (core / "hooks.json").write_text('{"hooks": {"Stop": []}}')
        elif name == "missing hooks.json":
            self.inside(rails / "hooks.json").unlink()
        elif name == "missing hooks directory":
            shutil.rmtree(self.inside(rails))
        elif name == "not JSON":
            (core / "hooks.json").write_text("{broken")
        elif name == "count mismatch":
            hooks = self.live_hooks()
            guard = next(b for b in hooks["PreToolUse"] if b.get("matcher") == MCP_MATCHER)
            hooks["PreToolUse"].append(json.loads(json.dumps(guard)))  # a second copy of a declared triple
            self.settings.write_text(json.dumps({"model": "keep", "hooks": hooks}))
        else:
            raise AssertionError(name)

    RULE2_FAULTS = ("unreadable hooks directory", "unreadable hooks.json", "empty object", "empty hooks",
                    "events without hooks", "missing hooks.json", "missing hooks directory", "not JSON",
                    "count mismatch")

    def test_rule2_faults_stop_before_any_write(self) -> None:
        for name in self.RULE2_FAULTS:
            with self.subTest(fault=name):
                self.git("checkout", "--", "plugins")
                self.git("clean", "-qfd", "plugins")
                self.settings.write_bytes(self.start)
                self.retire()  # a removal is pending, so any write would show
                self.fault(name)
                before = self.snapshot()
                for args in ((), ("--dry-run",)):
                    self.sync(*args, code=2)
                    self.assertEqual(self.snapshot(), before, args)
                self.assertEqual(self.leftovers(), [])
                for path in (self.repo / "plugins/harness-core/hooks", self.repo / "plugins/harness-core/hooks/hooks.json"):
                    if path.exists():
                        path.chmod(0o755 if path.is_dir() else 0o644)

    def test_rule2_a_malformed_record_or_settings_stops_the_sync(self) -> None:
        self.retire()
        for record in ('{"version": 1, "registrations": {}}', '{"registrations": []}', '[]', '{broken'):
            with self.subTest(record=record):
                self.record.write_text(record)
                before = self.snapshot()
                self.sync(code=2)
                self.assertEqual(self.snapshot(), before)
        self.record.write_text('{"version": 1, "registrations": []}')
        for settings in ('{"hooks": []}', '{"hooks": {"Stop": {}}}', '{"hooks": {"Stop": [{"hooks": [7]}]}}', '{broken'):
            with self.subTest(settings=settings):
                self.settings.write_text(settings)
                before = self.snapshot()
                self.sync(code=2)
                self.assertEqual(self.snapshot(), before)

    def test_rule2_a_personal_copy_of_a_declared_registration_stops_the_sync(self) -> None:
        guard = next(key for key in self.manifest_a
                     if key[0] == "PreToolUse" and "credential_file_read_guard.sh" in key[2])
        hooks = self.live_hooks()
        hooks["PreToolUse"].insert(0, {"matcher": guard[1], "hooks": [
            {"type": "command", "command": guard[2], "timeout": 99}]})
        self.settings.write_text(json.dumps({"hooks": hooks}))
        before = self.snapshot()
        self.assertIn("live 2, declared 1", self.sync(code=2))
        self.assertEqual(self.snapshot(), before)

    # Rule 3: restore puts back settings.json and the deployment record only.
    def test_rule3_restore_never_touches_the_hooks_tree(self) -> None:
        saved = self.home / "saved_a"
        self.state_tool("save", str(saved))
        record = self.record.read_bytes()
        self.retire()
        self.sync()
        hook = self.live / "hooks/bash_command_guard.sh"
        hook.write_text(hook.read_text() + "# newer\n")
        locked = self.live / "hooks/locked"
        locked.mkdir()
        (locked / "keep").write_text("keep\n")
        locked.chmod(0o500)
        self.addCleanup(locked.chmod, 0o755)
        tree = {p: p.read_bytes() for p in (self.live / "hooks").rglob("*") if p.is_file()}
        self.state_tool("restore", str(saved))
        self.assertEqual(self.settings.read_bytes(), self.start)
        self.assertEqual(self.record.read_bytes(), record)
        self.assertEqual({p: p.read_bytes() for p in (self.live / "hooks").rglob("*") if p.is_file()}, tree)
        self.assertEqual(self.leftovers(), [])

    def test_rule3_restore_with_a_missing_saved_item_changes_nothing(self) -> None:
        saved = self.home / "saved_a"
        self.state_tool("save", str(saved))
        self.retire()
        self.sync()
        self.inside(saved / hook_wiring_state.RECORD_NAME).unlink()
        before = self.snapshot()
        self.state_tool("restore", str(saved), code=2)
        self.assertEqual(self.snapshot(), before)

    def test_rule3_a_saved_directory_never_replaces_settings_or_record(self) -> None:
        for name in ("settings.json", hook_wiring_state.RECORD_NAME):
            with self.subTest(item=name):
                live = self.live / name
                data = live.read_bytes()
                self.inside(live).unlink()
                live.mkdir()
                (live / "x").write_text("{}")
                self.state_tool("save", str(self.home / f"saved_dir_{name}"), code=2)
                shutil.rmtree(self.inside(live))
                live.write_bytes(data)
        # A hand-made state claiming a directory is refused as well.
        saved = self.home / "saved_ok"
        self.state_tool("save", str(saved))
        state = json.loads((saved / "state.json").read_text())
        state["items"]["settings.json"] = "dir"
        (saved / "state.json").write_text(json.dumps(state))
        before = self.snapshot()
        self.state_tool("restore", str(saved), code=2)
        self.state_tool("verify", str(saved), code=2)
        self.assertEqual(self.snapshot(), before)

    # Rule 4: every write stays under HOME, is a renamed temporary file, and leaves none behind.
    def outside(self) -> Path:
        other = tempfile.TemporaryDirectory()
        self.addCleanup(other.cleanup)
        path = Path(other.name).resolve()
        self.assertFalse(str(path).startswith(str(self.home.resolve())))
        return path

    def test_rule4_a_backup_directory_linked_outside_home_is_refused(self) -> None:
        elsewhere = self.outside()
        backups = self.home / "sanada_backup_persistent"
        if backups.exists():
            shutil.rmtree(self.inside(backups))
        backups.symlink_to(elsewhere)
        saved = self.home / "saved_a"
        self.state_tool("save", str(saved))
        self.retire()
        before = self.snapshot()
        self.assertIn("outside", self.sync(code=2))
        self.assertEqual(self.snapshot(), before)
        self.state_tool("restore", str(saved), code=2)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_rule4_settings_linked_outside_home_are_refused(self) -> None:
        elsewhere = self.outside()
        target = elsewhere / "settings.json"
        target.write_bytes(self.settings.read_bytes())
        self.inside(self.settings).unlink()
        self.settings.symlink_to(target)
        saved = self.home / "saved_linked"
        self.state_tool("save", str(saved))
        self.retire()
        before, outside = self.snapshot(), sorted(p.name for p in elsewhere.iterdir())
        self.sync(code=2)
        self.state_tool("restore", str(saved), code=2)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(sorted(p.name for p in elsewhere.iterdir()), outside)
        self.assertEqual(target.read_bytes(), self.start)

    def test_rule4_a_hard_linked_hook_file_is_replaced_not_written_through(self) -> None:
        elsewhere = self.outside()
        foreign = elsewhere / "portable.sh"
        foreign.write_text("# someone else's file\n")
        live = self.live / "hooks/portable.sh"
        self.inside(live).unlink()
        os.link(foreign, live)
        self.sync()
        self.assertEqual(foreign.read_text(), "# someone else's file\n")
        self.assertEqual(live.read_bytes(), (self.repo / "plugins/harness-core/lib/portable.sh").read_bytes())
        self.assertNotEqual(live.stat().st_ino, foreign.stat().st_ino)

    def test_rule4_a_record_write_that_always_fails_changes_nothing(self) -> None:
        self.retire()
        before = (self.settings.read_bytes(), self.record.read_bytes())
        code = (
            "import os, runpy, sys\n"
            "real = os.replace\n"
            "def replace(src, dst, **kw):\n"
            "    if str(dst).endswith('harness-hooks-deployed.json'):\n"
            "        raise OSError('simulated read-only record')\n"
            "    return real(src, dst, **kw)\n"
            "os.replace = replace\n"
            "sys.argv = ['sync']\n"
            f"runpy.run_path({str(self.repo / 'scripts/sync_hooks_to_live.py')!r}, run_name='__main__')\n"
        )
        for attempt in (1, 2):
            result = subprocess.run([sys.executable, "-c", code], cwd=self.repo, env=self.env,
                                    capture_output=True, text=True, timeout=120)
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertEqual((self.settings.read_bytes(), self.record.read_bytes()), before, attempt)
            self.assertEqual(self.leftovers(), [], "no temporary file left")
        self.sync()
        self.assertEqual(self.harness_count(), self.manifest_triples())

    def test_rule4_a_failed_second_staging_leaves_no_temporary_file(self) -> None:
        self.retire()
        before = (self.settings.read_bytes(), self.record.read_bytes())
        code = (
            "import os, runpy, sys, tempfile\n"
            "real, calls = tempfile.mkstemp, []\n"
            "def mkstemp(*a, **kw):\n"
            "    if kw.get('prefix') == '.harness-sync_' and str(kw.get('dir', '')).endswith('.claude'):\n"
            "        calls.append(1)\n"
            "        if len(calls) == 2:\n"
            "            raise OSError('simulated full disk')\n"
            "    return real(*a, **kw)\n"
            "tempfile.mkstemp = mkstemp\n"
            "sys.argv = ['sync']\n"
            f"runpy.run_path({str(self.repo / 'scripts/sync_hooks_to_live.py')!r}, run_name='__main__')\n"
        )
        result = subprocess.run([sys.executable, "-c", code], cwd=self.repo, env=self.env,
                                capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertEqual((self.settings.read_bytes(), self.record.read_bytes()), before)
        self.assertEqual(self.leftovers(), [])

    def test_rule4_a_new_install_without_a_hooks_directory(self) -> None:
        self.inside(self.record).unlink()
        shutil.rmtree(self.inside(self.live / "hooks"))
        self.settings.write_text(json.dumps({"hooks": self.externals}))
        self.sync()
        self.assertEqual(self.harness_count(), self.manifest_a)
        self.assertEqual(self.leftovers(), [])

    # The protections stay registered, with their files in place, under every fault of the
    # round-4 review: #1 unreadable or empty declaration, #2 restore beside an unwritable
    # directory in the hooks tree, #5 backups linked outside HOME, #6 a hard-linked hook
    # file, #7 settings or record saved as a directory.
    def round4_faults(self):
        yield "#1 unreadable hooks directory", lambda: self.fault_and_sync("unreadable hooks directory")
        yield "#1 empty declaration", lambda: self.fault_and_sync("empty object")
        yield "#2 restore beside an unwritable directory", self.restore_beside_locked_directory
        yield "#5 backups linked outside HOME", self.backups_linked_outside
        yield "#6 hard-linked hook file", lambda: self.test_rule4_a_hard_linked_hook_file_is_replaced_not_written_through()
        yield "#7 settings saved as a directory", lambda: self.test_rule3_a_saved_directory_never_replaces_settings_or_record()

    def fault_and_sync(self, name: str) -> None:
        self.fault(name)
        self.sync(code=2)
        for path in (self.repo / "plugins/harness-core/hooks", self.repo / "plugins/harness-core/hooks/hooks.json"):
            path.chmod(0o755 if path.is_dir() else 0o644)  # before git can read them again
        self.git("checkout", "--", "plugins")
        self.retire()

    def restore_beside_locked_directory(self) -> None:
        saved = self.home / "saved_locked"
        self.state_tool("save", str(saved))
        locked = self.live / "hooks/locked"
        locked.mkdir(exist_ok=True)
        (locked / "keep").write_text("keep\n")
        locked.chmod(0o500)
        self.addCleanup(locked.chmod, 0o755)
        self.sync()
        self.state_tool("restore", str(saved))

    def backups_linked_outside(self) -> None:
        backups = self.home / "sanada_backup_persistent"
        moved = self.home / "backups_moved"
        if backups.exists():
            os.rename(backups, moved)
        backups.symlink_to(self.outside())
        self.sync(code=2)
        backups.unlink()
        if moved.exists():
            os.rename(moved, backups)

    def assert_protection_survives(self, hook: str) -> None:
        declared = Counter({k: n for k, n in self.manifest_a.items() if f"/{hook}" in k[2]})
        self.assertTrue(declared, hook)
        self.retire()
        for name, fault in self.round4_faults():
            with self.subTest(fault=name):
                fault()
                live = triples(self.live_hooks())
                for key, n in declared.items():
                    self.assertEqual(live[key], n, (name, key))
                source = next(self.repo.glob(f"plugins/harness-*/hooks/{hook}"))
                self.assertEqual((self.live / "hooks" / hook).read_bytes(), source.read_bytes(), name)

    def test_protection_credential_value_scrub_survives_every_fault(self) -> None:
        self.assert_protection_survives("credential_value_scrub.sh")

    def test_protection_credential_scrub_survives_every_fault(self) -> None:
        self.assert_protection_survives("credential_scrub.sh")

    def test_protection_bash_command_guard_survives_every_fault(self) -> None:
        self.assert_protection_survives("bash_command_guard.sh")

    def test_protection_branch_policy_guard_survives_every_fault(self) -> None:
        self.assert_protection_survives("branch_policy_guard.sh")

    def test_protection_sanada_autobackup_survives_every_fault(self) -> None:
        self.assert_protection_survives("sanada_autobackup.sh")

    def test_check7_missing_mcp_matcher_is_drift(self) -> None:
        self.assertEqual(self.drift().returncode, 0)
        hooks = self.live_hooks()
        hooks["PreToolUse"] = [b for b in hooks["PreToolUse"] if b.get("matcher") != MCP_MATCHER]
        self.settings.write_text(json.dumps({"hooks": hooks}))
        checked = self.drift()
        self.assertNotEqual(checked.returncode, 0)
        self.assertIn("DORMANT", checked.stdout)
        self.assertIn(f"[PreToolUse] credential_file_read_guard.sh (matcher {MCP_MATCHER})", checked.stdout)
        self.assertNotIn("IN SYNC", checked.stdout)

    def state_tool(self, *args: str, code: int = 0) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(["python3", str(self.repo / "scripts/lib/hook_wiring_state.py"), *args],
                                cwd=self.repo, env=self.env, capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return result

    def test_finding1_inherited_codex_and_kimi_homes_are_never_touched(self) -> None:
        outside = self.root / "outside"
        sentinels = []
        for name, sub in (("CODEX_HOME", "codex"), ("KIMI_CODE_HOME", "kimi")):
            (outside / sub / "plugins").mkdir(parents=True)
            (outside / sub / "config.toml").write_text(f"# {name} owned by the user\n")
            (outside / sub / "plugins/keep").write_text("keep\n")
            sentinels += [outside / sub / "config.toml", outside / sub / "plugins/keep"]
        before = {path: (path.stat().st_ino, path.read_bytes()) for path in sentinels}
        with mock.patch.dict(os.environ, {"CODEX_HOME": str(outside / "codex"),
                                          "KIMI_CODE_HOME": str(outside / "kimi")}):
            self.env = self.scratch_env()
        self.deploy_b_restore_a_deploy_b()
        self.assertEqual({path: (path.stat().st_ino, path.read_bytes()) for path in sentinels}, before)

    def test_rereview3_restore_and_verify_refuse_an_incomplete_saved_state(self) -> None:
        def damage_state(saved: Path) -> None:
            state = json.loads((saved / "state.json").read_text())
            del state["items"][hook_wiring_state.RECORD_NAME]
            (saved / "state.json").write_text(json.dumps(state))

        def damage_settings(saved: Path) -> None:
            (saved / "settings.json").write_text("{broken")

        def damage_hooks(saved: Path) -> None:
            self.inside(next((saved / "hooks").glob("*.sh"))).unlink()

        for damage in (damage_state, damage_settings, damage_hooks):
            with self.subTest(damage.__name__):
                saved = self.home / f"saved_{damage.__name__}"
                self.state_tool("save", str(saved))
                damage(saved)
                before = (self.settings.read_bytes(), self.record.read_bytes())
                self.state_tool("verify", str(saved), code=2)
                self.state_tool("restore", str(saved), code=2)
                self.assertEqual((self.settings.read_bytes(), self.record.read_bytes()), before)

    def test_rereview5_changes_made_while_sync_runs_are_kept(self) -> None:
        # The syntax gate runs bash -n on every hook; the first call edits the settings meanwhile.
        shim = self.root / "shim"
        shim.mkdir()
        edit = ("import json, os; p = os.environ['HOME'] + '/.claude/settings.json'; d = json.load(open(p)); "
                "d['addedDuringSync'] = True; d['hooks'].setdefault('Notification', []).append("
                "{'hooks': [{'type': 'command', 'command': '/opt/tools/added-during-sync'}]}); "
                "json.dump(d, open(p, 'w'))")
        (shim / "bash").write_text(
            "#!/bin/sh\n"
            f'if [ "$1" = "-n" ] && [ ! -e "{shim}/done" ]; then : > "{shim}/done"; '
            f"{sys.executable} -c \"{edit}\"; fi\n"
            'exec /bin/bash "$@"\n')
        (shim / "bash").chmod(0o755)
        self.env["PATH"] = f"{shim}:{self.env['PATH']}"
        self.retire()
        self.sync()
        self.assertTrue((shim / "done").exists())
        settings = json.loads(self.settings.read_text())
        self.assertTrue(settings.get("addedDuringSync"))
        self.assertEqual(triples(settings["hooks"])["Notification", "", "/opt/tools/added-during-sync"], 1)
        self.assertEqual(self.harness_count() - Counter({("Notification", "", "/opt/tools/added-during-sync"): 1}),
                         self.manifest_triples())

    def test_rereview6_a_program_named_sh_keeps_its_arguments_masked(self) -> None:
        hooks = self.live_hooks()
        hooks["Stop"].append({"hooks": [{"type": "command", "command": "/opt/tools/sh SECRET-SH-ARG"}]})
        self.settings.write_text(json.dumps({"hooks": hooks}))
        output = self.sync("--dry-run")
        self.assertIn("  = external [Stop] matcher='' <command> [2 words masked]", output)
        self.assertNotIn("SECRET-SH-ARG", output)

    def test_rereview7_subprocesses_see_only_scratch_locations(self) -> None:
        shown = subprocess.run([sys.executable, "-c", "import json, os, sys; "
                                f"print(json.dumps({{k: os.environ.get(k) for k in {list(VARS)!r}}}))"],
                               capture_output=True, text=True, timeout=60)
        for name, value in json.loads(shown.stdout).items():
            self.assertIsNotNone(value, name)
            assert_inside(value, self.root)

    def test_rereview10_prompt_hooks_never_read_standard_input(self) -> None:
        hooks = self.live_hooks()
        hooks["UserPromptSubmit"].append({"hooks": [{"type": "prompt", "prompt": "PROMPT-TEXT check"}]})
        self.settings.write_text(json.dumps({"hooks": hooks}))
        result = subprocess.run(["python3", str(self.repo / "scripts/sync_hooks_to_live.py"), "--dry-run"],
                                cwd=self.repo, env=self.env, input="STDIN-SECRET word\n",
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("STDIN-SECRET", result.stdout + result.stderr)
        self.assertNotIn("PROMPT-TEXT", result.stdout)
        self.assertNotIn("<unparsed command>", result.stdout)
        self.sync()
        self.assertIn({"type": "prompt", "prompt": "PROMPT-TEXT check"},
                      [h for b in self.live_hooks()["UserPromptSubmit"] for h in b["hooks"]])


if __name__ == "__main__":
    unittest.main()
