#!/usr/bin/env python3
"""Counting checks for scripts/measure_hook_cost.py on a fixture hook set."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/measure_hook_cost.py"
REAL_HOME = os.path.realpath(os.path.expanduser("~"))


def hook(command: str, matcher: str | None = None) -> dict:
    block = {"hooks": [{"type": "command", "command": command, "timeout": 5}]}
    if matcher is not None:
        block["matcher"] = matcher
    return block


FIXTURE = {
    "PreToolUse": [
        hook("grep -q x /dev/null; sed -n 1p /dev/null; exit 0", "Bash"),
        hook("grep -q x /dev/null; exit 0", "Read"),  # must not run for Bash
        hook(": noop", "*"),
    ],
    "PostToolUse": [
        hook("cat > /dev/null"),
        # exits 7 if the hook sees the real HOME or a PATH entry under it
        hook(f'case "$HOME:$PATH" in *"{REAL_HOME}/"*|"{REAL_HOME}:"*) exit 7;; esac; '
             'test -L "$HOME/.local/bin/harness-hook" || exit 8', "Bash|Edit"),
    ],
    "UserPromptSubmit": [hook("grep -q x /dev/null")],
}


class MeasureHookCostTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        tmp = Path(self.temp.name)
        self.a = tmp / "a.json"
        self.a.write_text(json.dumps({"hooks": FIXTURE}))
        smaller = json.loads(json.dumps(FIXTURE))
        del smaller["PostToolUse"][0]
        self.b = tmp / "b.json"
        self.b.write_text(json.dumps({"hooks": smaller}))
        self.out = tmp / "result.json"

    def tearDown(self) -> None:
        self.temp.cleanup()

    def run_script(self, *args: str) -> dict:
        done = subprocess.run([sys.executable, str(SCRIPT), *args, "--json", str(self.out)],
                              capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(self.out.read_text())

    def test_counts_matching_hooks_and_shimmed_commands(self) -> None:
        result = self.run_script("--a", f"{ROOT}={self.a}", "--pairs", "2", "--warmup", "0")
        shim = result["a"]["shim"]
        self.assertEqual(shim["hooks"], 4)
        self.assertEqual(shim["shim_by_command"], {"cat": 1, "grep": 1, "sed": 1})
        self.assertEqual(shim["shim_by_hook"]["PreToolUse:grep"], {"grep": 1, "sed": 1})
        self.assertEqual(shim["shims"], 3)
        for row in [shim, *result["a"]["trials"]]:
            self.assertEqual([h["exit"] for h in row["per_hook"]], [0, 0, 0, 0], row["per_hook"])
            self.assertGreaterEqual(row["wait_ms"], max(h["ms"] for h in row["per_hook"]) - 1)
        if shim["pids"] is not None and not result["pid_namespace"]:
            # strace count: one process per hook sh, plus grep, sed and cat;
            # bash/dash exec the last simple command, so allow that variation
            self.assertGreaterEqual(shim["pids"], 4)
            self.assertLessEqual(shim["pids"], 7)
        if result["pid_namespace"]:
            pids = [row["pids"] for row in result["a"]["trials"]]
            self.assertEqual(len(set(pids)), 1, pids)  # exact, not load-dependent
            self.assertGreaterEqual(pids[0], 4)

    def test_paired_difference(self) -> None:
        result = self.run_script("--a", f"{ROOT}={self.a}", "--b", f"{ROOT}={self.b}",
                                 "--pairs", "3", "--warmup", "0")
        self.assertEqual(result["paired"]["hooks"]["median"], -1)
        self.assertEqual(result["b"]["shim"]["shims"], 2)
        self.assertEqual(len(result["a"]["trials"]), 3)

    def test_matcher_follows_claude_code(self) -> None:
        sys.path.insert(0, str(SCRIPT.parent))
        from measure_hook_cost import matches
        for matcher, expected in [(None, True), ("", True), ("*", True), ("Bash", True),
                                  ("Bash|Read", True), ("Bas", False), ("Read|Grep", False),
                                  ("B.", True), ("mcp__.*", False), ("Write|Edit|apply_patch", False)]:
            self.assertEqual(matches(matcher, "Bash"), expected, matcher)

    def test_bad_wiring_exits_2(self) -> None:
        done = subprocess.run([sys.executable, str(SCRIPT), "--a", str(Path(self.temp.name))],
                              capture_output=True, text=True)
        self.assertEqual(done.returncode, 2)


if __name__ == "__main__":
    unittest.main()
