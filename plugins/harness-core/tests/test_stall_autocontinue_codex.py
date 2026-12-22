#!/usr/bin/env python3
import json
import os
import pathlib
import subprocess
import tempfile


HOOK = pathlib.Path(__file__).parents[1] / "hooks" / "stall_autocontinue.sh"


def run(message):
    with tempfile.TemporaryDirectory() as home:
        payload = {
            "hook_event_name": "Stop",
            "session_id": "fixture",
            "turn_id": "turn-1",
            "last_assistant_message": message,
            "stop_hook_active": False,
        }
        env = dict(os.environ, HOME=home)
        return subprocess.run(["bash", str(HOOK)], input=json.dumps(payload),
                              text=True, capture_output=True, env=env, check=False)


blocked = run("<invoke name=exec_command>broken")
assert blocked.returncode == 0
assert json.loads(blocked.stdout) == {
    "decision": "block",
    "reason": "あなたの直前のターンは tool 呼び出しの構文が壊れて parse されず、何も実行されないまま終了しました（stall）。正しい tool-call 構文で直前の呼び出しを再発行し、作業を続行してください。本当に作業が完了している場合のみ、tool を使わず完了報告で終えてください。",
}

normal = run("Task completed normally.")
assert normal.returncode == 0
assert not normal.stdout
# Issue #379: concurrent Stop hooks for one session must not lose counter updates.
payload = json.dumps({"hook_event_name": "Stop", "session_id": "race", "turn_id": "t",
                      "last_assistant_message": "<invoke name=x>broken",
                      "stop_hook_active": False})
for _ in range(3):
    with tempfile.TemporaryDirectory() as home:
        env = dict(os.environ, HOME=home)
        procs = [subprocess.Popen(["bash", str(HOOK)], stdin=subprocess.PIPE,
                                  stdout=subprocess.DEVNULL, text=True, env=env)
                 for _ in range(4)]
        for p in procs:
            p.stdin.write(payload)
            p.stdin.close()
        for p in procs:
            p.wait(timeout=60)
        count = pathlib.Path(home, ".claude/state/stall_autocontinue/race").read_text().split()[0]
        assert count == "4", count

print("stall_autocontinue Codex adapter: OK")
