#!/usr/bin/env python3
"""Regression tests for the host-local hook wiring drift checker."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from isolation import IsolatedTestCase  # noqa: E402


ROOT = Path(__file__).resolve().parents[2]
CHECKER = ROOT / "scripts" / "check_hook_wiring_drift.py"


def block(command: str) -> dict[str, object]:
    return {"hooks": [{"type": "command", "command": command}]}


class HookWiringDriftTest(IsolatedTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.live = self.root / "settings.json"
        self.plugins = self.root / "plugins"
        self.hooks_json = self.plugins / "harness-core" / "hooks" / "hooks.json"
        self.hooks_json.parent.mkdir(parents=True)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def write(
        self,
        *,
        live: dict[str, list[dict[str, object]]],
        plugin: dict[str, list[dict[str, object]]],
    ) -> None:
        self.live.write_text(json.dumps({"hooks": live}))
        self.hooks_json.write_text(json.dumps({"hooks": plugin}))

    def invoke(self) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                "python3",
                str(CHECKER),
                "--live",
                str(self.live),
                "--plugins",
                str(self.plugins),
            ],
            text=True,
            capture_output=True,
            check=False,
        )

    def test_in_sync_is_zero(self) -> None:
        wiring = {"PreToolUse": [block("/repo/hooks/guard.sh")]}
        self.write(live=wiring, plugin=wiring)
        result = self.invoke()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("IN SYNC", result.stdout)

    def test_orphan_and_dormant_are_both_drift(self) -> None:
        self.write(
            live={"PreToolUse": [block("/live/hooks/orphan.sh")]},
            plugin={"Stop": [block("/repo/hooks/dormant.py")]},
        )
        result = self.invoke()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("ORPHAN", result.stdout)
        self.assertIn("orphan.sh", result.stdout)
        self.assertIn("DORMANT", result.stdout)
        self.assertIn("dormant.py", result.stdout)

    def test_allowlisted_live_only_hook_is_ignored(self) -> None:
        guard = block("/repo/hooks/guard.sh")
        self.write(
            live={"SessionEnd": [block("/integration/session_end_ingest.sh")], "Stop": [guard]},
            plugin={"Stop": [guard]},
        )
        result = self.invoke()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("IN SYNC", result.stdout)

    def test_round5_an_empty_or_unreadable_declaration_is_an_error(self) -> None:
        guard = block("/repo/hooks/guard.sh")
        for plugin in ({}, {"Stop": []}, {"Stop": [{"hooks": []}]}):
            with self.subTest(plugin=plugin):
                self.write(live={"Stop": [guard]}, plugin=plugin)
                result = self.invoke()
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertNotIn("IN SYNC", result.stdout)
        self.write(live={"Stop": [guard]}, plugin={"Stop": [guard]})
        self.hooks_json.parent.chmod(0)
        try:
            result = self.invoke()
        finally:
            self.hooks_json.parent.chmod(0o755)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertNotIn("IN SYNC", result.stdout)

    def test_extensionless_bin_entrypoint_survives_live_path_rewrite(self) -> None:
        self.write(
            live={
                "SessionStart": [
                    block(
                        f'"{self.plugins.resolve()}/harness-core/bin/'
                        'install-cache-safe-entrypoints"'
                    )
                ]
            },
            plugin={
                "SessionStart": [
                    block(
                        '"${CLAUDE_PLUGIN_ROOT}/bin/'
                        'install-cache-safe-entrypoints"'
                    )
                ]
            },
        )
        result = self.invoke()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("live-wired: 1  plugin-wired: 1", result.stdout)

    def test_declared_command_elsewhere_or_with_other_arguments_is_drift(self) -> None:
        # Review finding 4: the expanded command is compared, not the hook name.
        guard = "${CLAUDE_PLUGIN_ROOT}/bin/guard.sh"
        mcp = {"matcher": "mcp__.*__read_file$", "hooks": [{"type": "command", "command": f'bash "{guard}"'}]}
        live_guard = f'bash "{self.plugins.resolve()}/harness-core/bin/guard.sh"'
        for name, command in (
            ("other directory", 'bash "/srv/other/plugins/harness-core/bin/guard.sh"'),
            ("other arguments", live_guard + " --relaxed"),
        ):
            with self.subTest(name):
                live = dict(mcp, hooks=[{"type": "command", "command": command}])
                self.write(live={"PreToolUse": [live]}, plugin={"PreToolUse": [mcp]})
                result = self.invoke()
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn("DORMANT", result.stdout)
                self.assertNotIn("--relaxed", result.stdout)
        twice = [dict(mcp, hooks=[{"type": "command", "command": live_guard}])] * 2
        self.write(live={"PreToolUse": twice}, plugin={"PreToolUse": [mcp, mcp]})
        result = self.invoke()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertNotIn("DUPLICATE", result.stdout)

    def test_plugin_root_in_an_argument_is_not_named(self) -> None:
        # Review finding 5: only the executed word may name an entry point.
        command = '/opt/jobs/run --config "${CLAUDE_PLUGIN_ROOT}/hooks/private_name.sh"'
        self.write(live={"PreToolUse": [block(command)]}, plugin={})
        self.hooks_json.write_text(json.dumps({"hooks": {"Stop": [block("/repo/hooks/guard.sh")]}}))
        result = self.invoke()
        self.assertIn("UNRESOLVED_PLUGIN_ROOT", result.stdout)
        self.assertNotIn("private_name", result.stdout)

    def test_quoted_separator_does_not_start_a_command(self) -> None:
        # Re-review finding 6: a quoted ";" is an argument, so the next word is one too.
        command = '/opt/jobs/run ";" "${CLAUDE_PLUGIN_ROOT}/hooks/private_name.sh"'
        self.write(live={"PreToolUse": [block(command)]}, plugin={"Stop": [block("/repo/hooks/guard.sh")]})
        result = self.invoke()
        self.assertIn("UNRESOLVED_PLUGIN_ROOT", result.stdout)
        self.assertNotIn("private_name", result.stdout)

    def test_extra_copy_of_an_unnamed_declared_command_is_drift(self) -> None:
        # Re-review finding 9: no hook name can be taken from this command.
        report = block("bash /opt/tasks/report-today.sh")
        self.write(live={"Stop": [report, report]}, plugin={"Stop": [report]})
        result = self.invoke()
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("DUPLICATE", result.stdout)
        self.assertNotIn("IN SYNC", result.stdout)

    def test_round3_5_escaped_separator_never_names_an_argument(self) -> None:
        command = r'find /data -exec /opt/x {} \; "${CLAUDE_PLUGIN_ROOT}/hooks/private_tail.sh"'
        self.write(live={"PreToolUse": [block(command)]}, plugin={"Stop": [block("/repo/hooks/guard.sh")]})
        result = self.invoke()
        self.assertIn("UNRESOLVED_PLUGIN_ROOT", result.stdout)
        self.assertNotIn("private_tail", result.stdout)

    def test_round3_8_unnamed_declared_command_under_another_matcher_is_drift(self) -> None:
        report = "bash /opt/tasks/report-today.sh"
        bash, write = dict(block(report), matcher="Bash"), dict(block(report), matcher="Write")
        self.write(live={"PreToolUse": [bash, write]}, plugin={"PreToolUse": [bash]})
        result = self.invoke()
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertNotIn("IN SYNC", result.stdout)

    def test_unresolved_plugin_root_is_drift_even_when_entrypoint_matches(self) -> None:
        unresolved = (
            '"${CLAUDE_PLUGIN_ROOT}/bin/'
            'install-cache-safe-entrypoints"'
        )
        self.write(
            live={"SessionStart": [block(unresolved)]},
            plugin={"SessionStart": [block(unresolved)]},
        )
        result = self.invoke()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("UNRESOLVED_PLUGIN_ROOT", result.stdout)
        self.assertIn("install-cache-safe-entrypoints", result.stdout)
        self.assertNotIn("IN SYNC", result.stdout)

    def test_missing_extensionless_bin_entrypoint_is_dormant(self) -> None:
        self.write(
            live={},
            plugin={
                "SessionStart": [
                    block(
                        '"${CLAUDE_PLUGIN_ROOT}/bin/'
                        'install-cache-safe-entrypoints"'
                    )
                ]
            },
        )
        result = self.invoke()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("DORMANT", result.stdout)
        self.assertIn("install-cache-safe-entrypoints", result.stdout)

    def test_dispatcher_bin_path_does_not_hide_actual_script(self) -> None:
        dispatcher = (
            'test -x "${HOME}/.local/bin/harness-hook" || '
            'exec bash "${CLAUDE_PLUGIN_ROOT}/hooks/'
        )
        self.write(
            live={
                "PreToolUse": [
                    block(dispatcher + 'live_guard.sh"; exit 0')
                ]
            },
            plugin={
                "PreToolUse": [
                    block(dispatcher + 'plugin_guard.py"; exit 0')
                ]
            },
        )
        result = self.invoke()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("live_guard.sh", result.stdout)
        self.assertIn("plugin_guard.py", result.stdout)
        self.assertNotIn("[PreToolUse] harness-hook", result.stdout)

    def test_malformed_input_is_checker_error(self) -> None:
        self.live.write_text("{broken")
        self.hooks_json.write_text(json.dumps({"hooks": {}}))
        result = self.invoke()
        self.assertEqual(result.returncode, 2)
        self.assertIn("HOOK WIRING CHECK ERROR", result.stderr)
        self.assertNotIn("Traceback", result.stderr)


if __name__ == "__main__":
    unittest.main()
