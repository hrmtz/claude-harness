"""The hooks.json fallback must not write bytecode into the plugin root (#615).

Under Codex, CLAUDE_PLUGIN_ROOT is the published cache generation. When
~/.local/bin/harness-hook is missing, the fallback runs the plugin's own Python
there, and a __pycache__ it leaves makes codex_cache_safe.py refuse every later
launch as test residue. Synthetic input only; HOME is a temp dir.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

PLUGINS = Path(__file__).resolve().parents[2]
PROBE = "2>/dev/null || "
SWITCHED = ("exec env PYTHONDONTWRITEBYTECODE=1 ", "{ env PYTHONDONTWRITEBYTECODE=1 ")


def commands(manifest):
    def walk(node):
        if isinstance(node, dict):
            if isinstance(node.get("command"), str):
                yield node["command"]
            for value in node.values():
                yield from walk(value)
        elif isinstance(node, list):
            for value in node:
                yield from walk(value)
    yield from walk(json.loads(manifest.read_text()))


def entry(manifest, event, needle):
    hooks = json.loads(manifest.read_text())["hooks"][event]
    found = [h["command"] for b in hooks for h in b["hooks"] if needle in h["command"]]
    assert found, needle
    return found[0]


class FallbackNoBytecode(unittest.TestCase):
    def test_every_fallback_disables_bytecode(self):
        manifests = sorted(PLUGINS.glob("*/hooks/hooks.json")) + sorted(PLUGINS.glob("*/hooks.json"))
        checked = 0
        for manifest in manifests:
            for command in commands(manifest):
                if "HARNESS_HOOK_DISPATCHER_ID" not in command:
                    continue
                fallback = command.split(PROBE, 1)[1]
                with self.subTest(manifest=str(manifest.relative_to(PLUGINS)), command=command[-80:]):
                    self.assertTrue(fallback.startswith(SWITCHED), fallback[:60])
                checked += 1
        self.assertGreater(checked, 60)

    def run_fallback(self, plugin, event, needle):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp, "cache", plugin)
            shutil.copytree(PLUGINS / plugin, root, ignore=shutil.ignore_patterns("__pycache__"))
            home = Path(tmp, "home")
            home.mkdir()  # no ~/.local/bin/harness-hook: the fallback runs
            command = entry(root / "hooks/hooks.json", event, needle)
            env = {"PATH": os.environ["PATH"], "HOME": str(home), "CLAUDE_PLUGIN_ROOT": str(root), "TMPDIR": tmp}
            env.pop("PYTHONDONTWRITEBYTECODE", None)
            hook_input = {"hook_event_name": event, "session_id": "s1", "cwd": tmp,
                          "transcript_path": f"{tmp}/none.jsonl", "tool_name": "Read",
                          "tool_input": {"file_path": f"{tmp}/a.txt"}, "tool_response": {"content": "x"}}
            subprocess.run(["bash", "-c", command], input=json.dumps(hook_input).encode(), env=env,
                           cwd=tmp, capture_output=True, timeout=60)
            return sorted(str(p.relative_to(root)) for p in root.rglob("__pycache__"))

    def test_python_fallback_leaves_no_pycache(self):
        # credential_notification_scrub.py imports sibling modules from hooks/.
        self.assertEqual(self.run_fallback("harness-core", "PostToolUse", "credential_notification_scrub.py"), [])

    def test_bash_fallback_child_python_leaves_no_pycache(self):
        # magi_autorun_hook.sh starts python3 on scripts/, which imports its siblings.
        self.assertEqual(self.run_fallback("harness-magi-codex", "Stop", "magi_autorun_hook.sh"), [])


if __name__ == "__main__":
    unittest.main()
