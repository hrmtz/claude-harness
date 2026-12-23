#!/usr/bin/env python3
"""Codex 0.179.0 PreToolUse launch decisions (#541). Never run fixture commands."""
import json
import os
from pathlib import Path
import subprocess
import tempfile

from test_codex_hook_contract_smoke import GUARD, base_payload


def test_codex_shell_launches():
    cases = json.loads(Path(__file__).with_name("codex_shell_launches.json").read_text())
    # The ephemeral tty launch has no tty flag and a null transcript_path.
    payload = base_payload("PreToolUse", None)
    assert payload["tool_name"] == "Bash" and isinstance(payload["turn_id"], str) and payload["turn_id"]
    print("Codex 0.179.0 launch shape: 1/1")
    with tempfile.TemporaryDirectory() as home:
        def check(command, expected):
            payload["tool_input"] = {"command": command}
            result = subprocess.run(
                ["bash", GUARD], input=json.dumps(payload), text=True, capture_output=True,
                env={"HOME": home, "PATH": os.environ["PATH"]}, check=True, timeout=8,
            )
            if expected == "allow":
                assert not result.stdout.strip(), command
            else:
                decision = json.loads(result.stdout or "{}").get("hookSpecificOutput", {})
                assert decision.get("permissionDecision") == "deny", command
                assert "write_stdin" in decision["permissionDecisionReason"], command

        for expected in ("deny", "allow"):
            commands = cases[expected]
            assert commands
            for command in commands:
                check(command, expected)
            print(f"Codex shell launch {expected}: {len(commands)}/{len(commands)}")

        del payload["turn_id"]
        check("bash", "allow")
        print("Other Bash client unchanged: 1/1")


if __name__ == "__main__":
    test_codex_shell_launches()
