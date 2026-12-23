#!/usr/bin/env python3
"""Codex 0.179.0 and agy 1.6.2 launch decisions (#541, #543). Never run fixture commands."""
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
        # Synthetic copy of the agy 1.6.2 PreToolUse envelope. Recheck on upgrade.
        agy = {
            "hookEventName": "PreToolUse", "conversationId": "test", "rootConversationId": "test",
            "cwd": home, "workspacePaths": [home], "transcriptPath": str(Path(home) / "test.jsonl"),
            "artifactDirectoryPath": home, "modelName": "gemini-3.8-flash", "lastUserInput": "test",
            "stepIdx": 1, "toolCall": {
                "name": "run_command", "id": "call",
                "args": {"CommandLine": "bash", "toolSummary": "test", "WaitMsBeforeAsync": 500},
            },
        }
        assert agy["toolCall"]["name"] == "run_command"
        assert isinstance(agy["toolCall"]["args"]["CommandLine"], str)
        print("agy 1.6.2 launch shape: 1/1")

        def check(event, command, expected):
            if "toolCall" in event:
                event["toolCall"]["args"]["CommandLine"] = command
            else:
                event["tool_input"] = {"command": command}
            result = subprocess.run(
                ["bash", GUARD], input=json.dumps(event), text=True, capture_output=True,
                env={"HOME": home, "PATH": os.environ["PATH"]}, check=True, timeout=8,
            )
            if expected == "allow":
                assert not result.stdout.strip(), command
            elif "toolCall" in event:
                decision = json.loads(result.stdout or "{}")
                assert set(decision) == {"decision", "reason"} and decision["decision"] == "deny", command
                assert "manage_task" in decision["reason"], command
            else:
                decision = json.loads(result.stdout or "{}").get("hookSpecificOutput", {})
                assert decision.get("permissionDecision") == "deny", command
                assert "write_stdin" in decision["permissionDecisionReason"], command

        for expected in ("deny", "allow"):
            commands = cases[expected]
            assert commands
            for command in commands:
                check(payload, command, expected)
                check(agy, command, expected)
            print(f"Codex and agy shell launch {expected}: {len(commands)}/{len(commands)} pairs")

        del payload["turn_id"]
        check(payload, "bash", "allow")
        print("Other Bash client unchanged: 1/1")
        agy["toolCall"]["name"] = "other_tool"
        check(agy, "bash", "allow")
        print("Other agy tool unchanged: 1/1")


if __name__ == "__main__":
    test_codex_shell_launches()
