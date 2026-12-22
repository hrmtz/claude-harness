#!/usr/bin/env python3
"""Sync removes what a manifest removes (harness lightening plan, stage 1).

Each test names the stage 1 check it covers. The fixture deploys the real
plugin manifests into a scratch HOME, so the counts below follow the current
manifests (51 registrations when the plan was written).
"""

from __future__ import annotations

from collections import Counter
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts/lib"))
import hook_wiring_state  # noqa: E402

SESSION_END = (
    "nohup bash $HOME/projects/hippocampus-mcp/scripts/session_end_ingest.sh "
    "</dev/null >/dev/null 2>&1 & disown; exit 0"
)
# Arguments of the external commands below; none may appear in sync output.
SECRET_WORDS = ("--token=SECRET-VALUE-123", "SECRET-VALUE-123", "SECRET-ENV-456",
                "--channel", "ops-room", "/opt/data/x", "curl", "hippocampus-mcp")
MCP_MATCHER = "mcp__.*__(read_file|read_text_file|get_file)$"


def run(*args: str, cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True, timeout=120)
    if result.returncode:
        raise AssertionError(f"{args!r} failed ({result.returncode}):\n{result.stdout}{result.stderr}")
    return result


def triples(hooks: dict) -> Counter:
    return hook_wiring_state._blocks(hooks)


class SyncRemovalTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name).resolve()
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
        self.home = root / "home"
        self.live = self.home / ".claude"
        (self.live / "hooks").mkdir(parents=True)
        self.settings = self.live / "settings.json"
        self.record = self.live / hook_wiring_state.RECORD_NAME
        self.env = {**os.environ, "HOME": str(self.home)}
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
        self.assertEqual(sum(self.manifest_a.values()), 51, "the plan's counts assume 51 registrations")
        self.sync()
        self.start = self.settings.read_bytes()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def git(self, *args: str) -> subprocess.CompletedProcess[str]:
        return run("git", *args, cwd=self.repo, env={**os.environ, "GIT_CONFIG_GLOBAL": os.devnull})

    def sync(self, *args: str) -> str:
        return run("python3", str(self.repo / "scripts/sync_hooks_to_live.py"), *args,
                   cwd=self.repo, env=self.env).stdout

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
        self.assertEqual(sum(harness.values()), 38)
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
        for name in ("qwen4-auto", "session_end_ingest.sh", "watcher", "notify"):
            self.assertEqual(sum(name in line for line in kept), 1, name)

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
                self.assertIn("  = external [PreToolUse] matcher='Glob' test [", output)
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

    def deploy_b_restore_a_deploy_b(self, *sync_args: str) -> None:
        saved = self.home / "saved_a"
        hook_wiring_state_save = ["python3", str(self.repo / "scripts/lib/hook_wiring_state.py")]
        run(*hook_wiring_state_save, "save", str(saved), cwd=self.repo, env=self.env)
        self.unregister(2)
        self.sync(*sync_args)
        self.assertEqual(sum(self.harness_count().values()), 49)
        restored = run(*hook_wiring_state_save, "restore", str(saved), cwd=self.repo, env=self.env)
        self.assertIn("restored", restored.stdout)
        self.assertEqual(self.settings.read_bytes(), self.start)
        self.assertEqual(sum(self.harness_count().values()), 51)
        self.sync(*sync_args)
        self.assertEqual(sum(self.harness_count().values()), 49)
        self.assertEqual(self.harness_count(), self.manifest_triples())
        self.assert_externals_kept()

    def test_check8_restore_then_deploy_with_record(self) -> None:
        self.assertTrue(self.record.exists())
        self.deploy_b_restore_a_deploy_b()
        # Control: settings restored without the record leaves A's two registrations behind.
        self.settings.write_bytes(self.start)
        self.sync()
        self.assertEqual(sum(self.harness_count().values()), 51)

    def test_check8_restore_then_deploy_without_record(self) -> None:
        self.record.unlink()  # A was deployed before sync kept a record
        self.deploy_b_restore_a_deploy_b("--previous", self.rev_a)
        self.assertTrue(self.record.exists())
        saved_state = json.loads((self.home / "saved_a/state.json").read_text())
        self.assertEqual(saved_state["items"][hook_wiring_state.RECORD_NAME], "absent")

    def test_check9_dry_run_masks_external_arguments(self) -> None:
        self.unregister(13)
        guard = next(key for key in self.manifest_a if "credential_file_read_guard.sh" in key[2])
        hooks = self.live_hooks()
        hooks["PreToolUse"].append({"matcher": "Glob", "hooks": [
            {"type": "command", "command": guard[2] + " --token=SECRET-VALUE-123"},
            {"type": "command", "command": "bash -c 'curl --token=SECRET-VALUE-123 /opt/data/x'"},
            {"type": "command", "command": 'bash "unterminated SECRET-VALUE-123'},
        ]})
        self.settings.write_text(json.dumps({"hooks": hooks}))
        output = self.sync("--dry-run")
        self.assertIn("  = external [PreToolUse] matcher='Glob' bash [2 arguments masked]", output)
        self.assertIn("  = external [PreToolUse] matcher='Glob' <unparsed command>", output)
        for word in SECRET_WORDS:
            self.assertNotIn(word, output)
        # Removed harness commands may carry --hook themselves; the external qwen line may not.
        kept = "\n".join(line for line in output.splitlines() if line.startswith("  = external "))
        self.assertNotIn("--hook", kept)
        self.assertNotIn("disown", kept)
        self.assertNotIn("/dev/null", kept)
        for word in ("qwen4-auto", "session_end_ingest.sh", "watcher", "notify"):
            self.assertIn(word, output)


if __name__ == "__main__":
    unittest.main()
