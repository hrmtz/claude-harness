#!/usr/bin/env python3
"""Sync removes what a manifest removes (harness lightening plan, stage 1).

Each test names the stage 1 check or the review finding it covers. The fixture
deploys the real plugin manifests into a scratch HOME. Counts are taken from
the manifests the fixture starts with (51 registrations when the plan was
written), and a subclass reruns every test from a smaller manifest.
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
# Hooks stage 2 plans to unregister; the subclass below starts without them.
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
    START_WITHOUT: tuple[str, ...] = ()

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
        if self.START_WITHOUT and not drop_hooks(self.repo / "plugins", self.START_WITHOUT):
            self.skipTest("the manifests no longer register " + ", ".join(self.START_WITHOUT))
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
        self.assertGreater(self.n, 20, "the checks delete 13 registrations")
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

    def test_check1_removed_registrations_leave_live(self) -> None:
        removed = self.unregister(13)
        self.sync()
        harness = self.harness_count()
        self.assertEqual(sum(harness.values()), self.n - 13)
        self.assertEqual(harness, self.manifest_triples())
        self.assertEqual(max(harness.values()), 1, "duplicate registration")
        self.assertFalse(set(removed) & set(triples(self.live_hooks())))
        checked = self.drift()
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
        self.assertIn("IN SYNC", checked.stdout)
        self.assertNotIn("UNRESOLVED", checked.stdout)
        self.assertNotIn("DUPLICATE", checked.stdout)

    def test_check2_revert_restores_the_starting_file(self) -> None:
        record = self.record.read_bytes()
        self.unregister(13)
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
        self.unregister(13)
        self.sync()
        self.assertEqual(names(), before)
        self.assert_externals_kept()
        self.git("checkout", "--", "plugins")
        self.sync()
        self.assertEqual(names(), before)
        self.assert_externals_kept()

    def test_check4_dry_run_lists_each_removed_and_external_registration(self) -> None:
        removed = self.unregister(13)
        output = self.sync("--dry-run")
        self.assertEqual(self.settings.read_bytes(), self.start, "dry-run wrote settings")
        lines = output.splitlines()
        minus = Counter(line for line in lines if line.startswith("  - "))
        expected = Counter(f"  - [{e}] matcher={m!r} {c}" for (e, m, c) in removed.elements())
        self.assertEqual(minus, expected)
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
                hooks = json.loads(self.start)["hooks"]
                blocks = hooks["PreToolUse"]
                hooks["PreToolUse"] = [external, *blocks] if place == "first" else [*blocks, external]
                self.settings.write_text(json.dumps({"model": "keep", "hooks": hooks}))
                output = self.sync("--dry-run")
                self.assertIn("  = external [PreToolUse] matcher='Glob' <command> [", output)
                for step in ("B", "A"):
                    if step == "B":
                        self.unregister(13)
                    else:
                        self.git("checkout", "--", "plugins")
                    self.sync()
                    live = triples(self.live_hooks())
                    self.assertEqual(live["PreToolUse", "Glob", guard[2]], 1, step)
                    self.assertEqual(live[guard], self.manifest_triples()[guard], step)
                    self.assertEqual(sum(self.harness_count().values()) - 1,
                                     sum(self.manifest_triples().values()), step)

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

    def deploy_b_restore_a_deploy_b(self, *sync_args: str) -> None:
        saved = self.home / "saved_a"
        self.state_tool("save", str(saved))
        self.unregister(2)
        self.sync(*sync_args)
        self.assertEqual(sum(self.harness_count().values()), self.n - 2)
        restored = self.state_tool("restore", str(saved))
        self.assertIn("restored", restored.stdout)
        self.assertEqual(self.settings.read_bytes(), self.start)
        self.assertEqual(sum(self.harness_count().values()), self.n)
        self.sync(*sync_args)
        self.assertEqual(sum(self.harness_count().values()), self.n - 2)
        self.assertEqual(self.harness_count(), self.manifest_triples())
        self.assert_externals_kept()

    def test_check8_restore_then_deploy_with_record(self) -> None:
        self.assertTrue(self.record.exists())
        self.deploy_b_restore_a_deploy_b()
        # Control: settings restored without the record leaves A's two registrations behind.
        self.settings.write_bytes(self.start)
        self.sync()
        self.assertEqual(sum(self.harness_count().values()), self.n)

    def test_check8_restore_then_deploy_without_record(self) -> None:
        self.inside(self.record).unlink()  # A was deployed before sync kept a record
        self.deploy_b_restore_a_deploy_b("--previous", self.rev_a)
        self.assertTrue(self.record.exists())
        saved_state = json.loads((self.home / "saved_a/state.json").read_text())
        self.assertEqual(saved_state["items"][hook_wiring_state.RECORD_NAME], "absent")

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

    def test_finding2_unproven_registrations_of_harness_paths_are_kept(self) -> None:
        entry = next(key for key in self.manifest_a
                     if key[0] == "SessionStart" and "install-cache-safe-entrypoints" in key[2])
        extra = {
            ("SessionStart", "resume", entry[2]): 1,
            ("SessionStart", "", entry[2] + " --replace"): 1,
            ("Stop", "", f"bash {self.live}/hooks/personal.sh"): 1,
        }
        hooks = self.live_hooks()
        for (event, matcher, command) in extra:
            hooks[event].append({"matcher": matcher, "hooks": [{"type": "command", "command": command}]})
        self.settings.write_text(json.dumps({"model": "keep", "hooks": hooks}))
        for step in ("again", "B", "A"):
            if step == "B":
                self.unregister(13)
            elif step == "A":
                self.git("checkout", "--", "plugins")
            self.sync()
            live = triples(self.live_hooks())
            for key, count in extra.items():
                self.assertEqual(live[key], count, (step, key))

    def test_finding3_surplus_copies_of_an_owned_registration_are_kept(self) -> None:
        guard = next(key for key in self.manifest_a
                     if key[0] == "PreToolUse" and "credential_file_read_guard.sh" in key[2])
        hooks = self.live_hooks()
        copy = {"matcher": guard[1], "hooks": [{"type": "command", "command": guard[2]}]}
        hooks["PreToolUse"].append(copy)
        self.settings.write_text(json.dumps({"model": "keep", "hooks": hooks}))
        self.assertEqual(triples(hooks)[guard], 2)
        self.sync()
        self.assertEqual(triples(self.live_hooks())[guard], 2, "the copy the record does not cover is kept")
        self.sync()
        self.assertEqual(triples(self.live_hooks())[guard], 2)

    def test_finding7_unknown_origin_without_record_stops_before_writing(self) -> None:
        self.inside(self.record).unlink()
        hooks = self.live_hooks()
        block = next(b for b in hooks["PreToolUse"] if b.get("matcher") == MCP_MATCHER)
        block["hooks"][0]["command"] += " --edited"
        self.settings.write_text(json.dumps({"model": "keep", "hooks": hooks}))
        before = self.settings.read_bytes()
        backups = sorted((self.home / "sanada_backup_persistent").iterdir())
        for args in ((), ("--dry-run",)):
            with self.subTest(args=args):
                message = self.sync(*args, code=2)
                self.assertIn("--previous", message)
                self.assertNotIn("--edited", message)
                self.assertEqual(self.settings.read_bytes(), before)
                self.assertFalse(self.record.exists())
                self.assertEqual(sorted((self.home / "sanada_backup_persistent").iterdir()), backups)
        # A host with no harness wiring at all is a new install and deploys.
        self.settings.write_text(json.dumps({"hooks": self.externals}))
        self.sync()
        self.assertEqual(self.harness_count(), self.manifest_a)

    def test_finding7_restored_no_record_state_needs_previous(self) -> None:
        self.inside(self.record).unlink()
        self.state_tool("save", str(self.home / "saved_a"))
        self.unregister(2)
        self.sync("--previous", self.rev_a)
        self.state_tool("restore", str(self.home / "saved_a"))
        self.assertFalse(self.record.exists())
        self.sync(code=2)
        self.assertFalse(self.record.exists())
        self.assertEqual(self.settings.read_bytes(), self.start)
        self.sync("--previous", self.rev_a)
        self.assertEqual(self.harness_count(), self.manifest_triples())

    def test_finding8_unreadable_record_stops_before_any_write(self) -> None:
        hook = self.inside(next((self.live / "hooks").glob("*.sh")))
        hook.write_text(hook.read_text() + "# local edit\n")
        self.record.write_text('{"version": 1, "registrations": [["Stop", "", 7, 1]]}')
        before = {p: p.read_bytes() for p in (hook, self.settings, self.record)}
        self.assertIn("deployment record", self.sync(code=2))
        self.assertEqual({p: p.read_bytes() for p in before}, before)

    def test_finding8_restore_with_a_missing_saved_item_changes_nothing(self) -> None:
        saved = self.home / "saved_a"
        self.state_tool("save", str(saved))
        self.unregister(2)
        self.sync()
        self.inside(saved / hook_wiring_state.RECORD_NAME).unlink()
        before = (self.settings.read_bytes(), self.record.read_bytes())
        self.state_tool("restore", str(saved), code=2)
        self.assertEqual((self.settings.read_bytes(), self.record.read_bytes()), before)

    def test_check9_dry_run_masks_external_arguments(self) -> None:
        self.unregister(13)
        guard = next(key for key in self.manifest_a if "credential_file_read_guard.sh" in key[2])
        hooks = self.live_hooks()
        hooks["PreToolUse"].append({"matcher": "Glob", "hooks": [
            {"type": "command", "command": guard[2] + " --token=SECRET-VALUE-123"},
            {"type": "command", "command": "bash -c 'curl --token=SECRET-VALUE-123 /opt/data/x'"},
            {"type": "command", "command": 'bash "unterminated SECRET-VALUE-123'},
            # Review finding 5: a script named like a wrapper must not expose its argument.
            {"type": "command", "command": "bash /opt/jobs/env DISPLAYARG-SECRET"},
            # Round 3 finding 5: a command substitution inside an assignment.
            {"type": "command", "command": "TOKEN=$(cat /secret/SUBST-SECRET) /opt/run SUBST-ARG"},
        ]})
        self.settings.write_text(json.dumps({"hooks": hooks}))
        output = self.sync("--dry-run")
        self.assertIn("  = external [PreToolUse] matcher='Glob' bash [2 arguments masked]", output)
        self.assertIn("  = external [PreToolUse] matcher='Glob' <unparsed command>", output)
        self.assertIn("  = external [PreToolUse] matcher='Glob' bash [2 arguments masked]", output)
        for word in (*SECRET_WORDS, "DISPLAYARG-SECRET", "SUBST-SECRET", "SUBST-ARG", "/opt/run", "env [",
                     "qwen4-auto", "session_end_ingest.sh", "watcher", "notify"):
            self.assertNotIn(word, output)
        # Removed harness commands may carry --hook themselves; the external qwen line may not.
        kept = "\n".join(line for line in output.splitlines() if line.startswith("  = external "))
        self.assertNotIn("--hook", kept)
        self.assertNotIn("disown", kept)
        self.assertNotIn("/dev/null", kept)

    def single_hook(self) -> str:
        """A hook registered exactly once in manifest A, whichever manifests the fixture starts from."""
        names = Counter(re.findall(r"(?:hooks|bin)/([\w.-]+)", c)[-1] for (_, _, c) in self.manifest_a.elements())
        return sorted(name for name, n in names.items() if n == 1 and "credential" not in name)[-1]

    def test_rereview1_a_new_declaration_never_removes_a_personal_copy(self) -> None:
        # A hook is withdrawn; the owner then registers it personally.
        hook = self.single_hook()
        drop_hooks(self.repo / "plugins", (hook,))
        withdrawn = self.manifest_a - self.manifest_triples()
        self.assertEqual(sum(withdrawn.values()), 1)
        self.sync()
        (event, matcher, command), = withdrawn
        hooks = self.live_hooks()
        hooks.setdefault(event, []).append({"matcher": matcher, "hooks": [{"type": "command", "command": command}]})
        self.settings.write_text(json.dumps({"model": "keep", "hooks": hooks}))
        self.git("checkout", "--", "plugins")  # declared again: the record does not own the live copy
        plan = self.sync("--dry-run")
        self.assertIn(f"  + [{event}] matcher={matcher!r} {command}", plan)
        self.sync()
        self.assertEqual(triples(self.live_hooks())[event, matcher, command], 2)
        drop_hooks(self.repo / "plugins", (hook,))  # withdrawn again
        self.sync()
        # Two live copies, one recorded: which is ours is doubtful, so both stay and drift reports it.
        self.assertEqual(triples(self.live_hooks())[event, matcher, command], 2, "the personal copy survives")
        result = self.drift()
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)

    def test_rereview2_no_record_restore_then_stage2_pair_needs_previous(self) -> None:
        if self.START_WITHOUT or not all(any(f"/{h}" in c for (_, _, c) in self.manifest_a) for h in STAGE2_HOOKS):
            self.skipTest("the manifests do not register the stage 2 pair")
        self.inside(self.record).unlink()
        self.state_tool("save", str(self.home / "saved_a"))
        self.assertEqual(drop_hooks(self.repo / "plugins", STAGE2_HOOKS), 2)
        self.sync("--previous", self.rev_a)
        self.state_tool("restore", str(self.home / "saved_a"))
        self.assertIn("--previous", self.sync(code=2))
        self.assertIn("--previous", self.sync("--dry-run", code=2))
        self.assertEqual(self.settings.read_bytes(), self.start)
        self.assertFalse(self.record.exists())
        self.sync("--previous", self.rev_a)
        self.assertEqual(sum(self.harness_count().values()), self.n - 2)
        self.assertEqual(self.drift().returncode, 0)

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

    def test_rereview4_failed_record_write_puts_everything_back(self) -> None:
        self.unregister(2)
        before = (self.settings.read_bytes(), self.record.read_bytes())
        code = (
            "import os, runpy, sys\n"
            "real, failed = os.replace, []\n"
            "def replace(src, dst, **kw):\n"
            "    if str(dst).endswith('harness-hooks-deployed.json') and not failed:\n"
            "        failed.append(dst)\n"
            "        raise OSError('simulated full disk')\n"
            "    return real(src, dst, **kw)\n"
            "os.replace = replace\n"
            f"sys.argv = ['sync']\n"
            f"runpy.run_path({str(self.repo / 'scripts/sync_hooks_to_live.py')!r}, run_name='__main__')\n"
        )
        result = subprocess.run([sys.executable, "-c", code], cwd=self.repo, env=self.env,
                                capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertEqual((self.settings.read_bytes(), self.record.read_bytes()), before)
        self.sync()
        self.assertEqual(self.harness_count(), self.manifest_triples())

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
        self.unregister(2)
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

    def test_round3_1_the_record_wins_over_an_older_previous(self) -> None:
        hook = self.single_hook()
        drop_hooks(self.repo / "plugins", (hook,))
        withdrawn = self.manifest_a - self.manifest_triples()
        self.sync()  # the record now says B
        (event, matcher, command), = withdrawn
        hooks = self.live_hooks()
        hooks.setdefault(event, []).append({"matcher": matcher, "hooks": [{"type": "command", "command": command}]})
        self.settings.write_text(json.dumps({"model": "keep", "hooks": hooks}))
        self.sync("--previous", self.rev_a)  # A once owned this triple; the record says B does not
        self.assertEqual(triples(self.live_hooks())[event, matcher, command], 1, "the personal copy survives")

    def test_round3_2_a_record_write_that_always_fails_changes_nothing(self) -> None:
        self.unregister(2)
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
            self.assertEqual(list(self.live.glob(".harness-sync_*")), [], "no temporary file left")

    def test_round3_3_malformed_record_or_settings_are_hard_failures(self) -> None:
        good = self.record.read_bytes()
        for record in ('{"version": 1, "registrations": {}}', '{"registrations": []}', '[]'):
            with self.subTest(record=record):
                self.record.write_text(record)
                before = self.settings.read_bytes()
                self.sync(code=2)
                self.assertEqual(self.settings.read_bytes(), before)
                saved = self.home / f"saved_{abs(hash(record))}"
                self.state_tool("save", str(saved))
                self.state_tool("verify", str(saved), code=2)
                self.state_tool("restore", str(saved), code=2)
        self.record.write_bytes(good)
        for settings in ('{"hooks": []}', '{"hooks": {"Stop": {}}}', '{"hooks": {"Stop": [{"hooks": [7]}]}}'):
            with self.subTest(settings=settings):
                self.settings.write_text(settings)
                self.sync(code=2)
                self.assertEqual(self.settings.read_text(), settings)
                saved = self.home / f"saved_{abs(hash(settings))}"
                self.state_tool("save", str(saved))
                self.state_tool("verify", str(saved), code=2)
                self.state_tool("restore", str(saved), code=2)

    def test_round3_4_an_unreadable_previous_manifest_stops_the_sync(self) -> None:
        self.inside(self.record).unlink()
        self.unregister(2)
        shim = self.root / "git-shim"
        shim.mkdir()
        real_git = shutil.which("git")
        (shim / "git").write_text(
            "#!/bin/sh\n"
            'case "$*" in *show*:plugins/harness-core/hooks/hooks.json*) echo "simulated read error" >&2; exit 128;; esac\n'
            f'exec "{real_git}" "$@"\n')
        (shim / "git").chmod(0o755)
        self.env["PATH"] = f"{shim}:{self.env['PATH']}"
        before = self.settings.read_bytes()
        self.assertIn("simulated read error", self.sync("--previous", self.rev_a, code=2))
        self.assertEqual(self.settings.read_bytes(), before)
        self.assertFalse(self.record.exists())

    def test_round3_6_nothing_is_created_outside_the_target_home(self) -> None:
        other = tempfile.TemporaryDirectory()
        self.addCleanup(other.cleanup)
        elsewhere = Path(other.name).resolve()
        self.assertFalse(str(elsewhere).startswith(str(self.root)))
        target = elsewhere / "settings.json"
        target.write_bytes(self.settings.read_bytes())
        self.inside(self.settings).unlink()
        self.settings.symlink_to(target)
        saved = self.home / "saved_linked"
        self.state_tool("save", str(saved))
        before = sorted(p.name for p in elsewhere.iterdir())
        self.state_tool("restore", str(saved), code=2)
        self.unregister(2)
        self.sync(code=2)
        self.assertEqual(sorted(p.name for p in elsewhere.iterdir()), before)
        self.assertEqual(list(self.live.glob(".harness-sync_*")), [])

    def test_round3_10_a_personal_copy_placed_first_keeps_its_settings(self) -> None:
        guard = next(key for key in self.manifest_a
                     if key[0] == "PreToolUse" and "credential_file_read_guard.sh" in key[2])
        hooks = self.live_hooks()
        personal = {"type": "command", "command": guard[2], "timeout": 99}
        hooks["PreToolUse"].insert(0, {"matcher": guard[1], "hooks": [personal]})
        self.settings.write_text(json.dumps({"hooks": hooks}))
        self.sync()
        live = [h for b in self.live_hooks()["PreToolUse"] for h in b["hooks"] if h["command"] == guard[2]
                and (b.get("matcher") or "") == guard[1]]
        self.assertEqual(len(live), 2)
        self.assertIn(personal, live)

    def test_round3_11_a_new_install_without_a_hooks_directory(self) -> None:
        self.inside(self.record).unlink()
        shutil.rmtree(self.inside(self.live / "hooks"))
        self.settings.write_text(json.dumps({"hooks": self.externals}))
        self.sync()
        self.assertEqual(self.harness_count(), self.manifest_a)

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


class SyncRemovalFromSmallerManifestTest(SyncRemovalTest):
    """Review finding 9: the checks hold for any starting manifest, not only 51 registrations."""

    START_WITHOUT = STAGE2_HOOKS


if __name__ == "__main__":
    unittest.main()
