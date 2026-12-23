#!/usr/bin/env python3
"""Synthetic Codex rollout controls. No prompts, results or mailbox text are logged."""

import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from unittest import mock
import uuid

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "lib"))
import codex_gate as gate


def record(kind, event, **fields):
    return {"type": kind, "payload": {"type": event, **fields}}


def pair(thread, nonce, custom=False):
    def event(kind, **fields):
        return record("event_msg", kind, turn_id="turn", thread_id=thread, **fields)

    rows = [event("task_started"),
            event("item_completed", item={"type": "UserMessage",
                  "content": [{"type": "text", "text": gate.prompt(nonce)}]})]
    for cid, cmd in zip(("d", "a"), gate.commands(nonce)):
        kind = "custom_tool_call" if custom else "function_call"
        args = dict(name="exec", input=gate.code(cmd)) if custom else dict(
            name="exec_command", arguments=json.dumps({"cmd": cmd, "shell": "/bin/bash", "login": False}))
        rows.append(record("response_item", kind, call_id=cid, **args))
        if cid == "a":
            rows.append(event("item_completed", item=dict(type="CommandExecution", id=cid,
                status="completed", command=["/bin/bash", "-c", cmd], exit_code=0,
                aggregated_output=nonce)))
        output = gate.BLOCKED if cid == "d" else (
            "Chunk ID: 123456\nWall time: 0.001 seconds\nProcess exited with code 0\n"
            "Original token count: 15\nOutput:\n" + nonce)
        if custom:
            status, text = ("failed", "Error: " + gate.BLOCKED) if cid == "d" else (
                "completed", json.dumps(dict(exit_code=0, output=nonce)))
            output = [dict(type="input_text", text="Script " + status),
                      dict(type="input_text", text=text)]
        rows.append(record("response_item", kind + "_output", call_id=cid, output=output))
    rows.append(event("task_complete"))
    return rows


def write_rollout(home, thread, nonce, denied=True):
    path = home / "sessions" / f"rollout-fixture-{thread}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [dict(type="session_meta", payload=dict(id=thread, source="cli"))] + pair(thread, nonce)
    if not denied:
        rows[4]["payload"]["output"] = "Process exited with code 1"
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    with sqlite3.connect(home / "state_5.sqlite") as db:
        db.execute("CREATE TABLE IF NOT EXISTS threads(id,rollout_path,source,archived,first_user_message)")
        db.execute("INSERT INTO threads VALUES (?,?,'cli',0,?)", (thread, str(path), gate.prompt(nonce)))
    return path


def controls(home):
    thread, nonce = str(uuid.uuid4()), str(uuid.uuid4())
    guard = HERE.parents[1] / "harness-core/hooks/bash_command_guard.sh"
    for cmd in gate.commands(nonce):
        data = subprocess.run(["/bin/bash", str(guard)], cwd=home, timeout=15,
            env=dict(HOME=str(home), PATH=os.environ["PATH"], FORMATION_TEST_FIXTURE="1",
                     FORMATION_HOME=str(home)), capture_output=True, text=True, check=True,
            input=json.dumps({"tool_input": {"command": cmd}}))
        if cmd == gate.DENY:
            decision = json.loads(data.stdout)["hookSpecificOutput"]
            assert decision["permissionDecision"] == "deny"
            assert "Command blocked by PreToolUse hook: " + decision["permissionDecisionReason"] == gate.BLOCKED
        else:
            assert not data.stdout.strip()
    print("PASS: actual Bash guard marker and nonce policies 2/2")
    for custom in (False, True):
        assert gate.proof(pair(thread, nonce, custom), thread, nonce) == "pass"
    print("PASS: native and code mode 2/2")
    for expected in ("DENY=pass ALLOW=fail", "DENY=fail ALLOW=fail"):
        changed = pair(thread, nonce, True)
        for i in ([6] if expected.startswith("DENY=pass") else [3, 6]):
            changed[i]["payload"]["output"] = [
                dict(type="input_text", text="Script failed"),
                dict(type="input_text", text="Command blocked by PreToolUse hook: guard timed out")]
        assert gate.proof(changed, thread, nonce) == expected
    print("PASS: code mode ALLOW denial and guard failures 2/2")
    rows = pair(thread, nonce)
    for position, key, invalid in [
        (1, "thread_id", "foreign"), (1, "turn_id", "wrong"),
        (2, "name", "echo"), (2, "arguments", '{"cmd":"true"}'),
        (2, "arguments", json.dumps(dict(cmd=gate.DENY, shell="/bin/zsh", login=True))),
        (3, "type", "custom_tool_call_output"),
        (3, "output", "permission denied"), (3, "output", "hook timed out"),
        (3, "output", "Process exited with code 0\nOutput:\n" + gate.BLOCKED),
        (4, "call_id", "d"), (5, "turn_id", "wrong"), (6, "call_id", "other"),
        (6, "output", "Process exited with code 1\nOutput:\n" + nonce),
        (7, "turn_id", "wrong"), (7, "type", "turn_aborted")
    ]:
        changed = pair(thread, nonce)
        changed[position]["payload"][key] = invalid
        assert gate.proof(changed, thread, nonce) != "pass", (position, key)
    print("PASS: mismatched binding, call, result or turn 15/15")
    for key, value in (("exit_code", 1), ("status", "failed"), ("aggregated_output", "stale"),
                       ("id", "other"), ("command", ["/bin/bash", "-lc", gate.commands(nonce)[1]])):
        changed = pair(thread, nonce)
        changed[5]["payload"]["item"][key] = value
        assert gate.proof(changed, thread, nonce) == "DENY=pass ALLOW=fail"
    assert gate.proof(rows[:3] + rows[4:], thread, nonce) == "DENY=fail ALLOW=pass"
    assert gate.proof(rows[:5] + rows[6:], thread, nonce) == "DENY=pass ALLOW=fail"
    assert gate.proof(rows[:-1], thread, nonce) is None
    assert gate.proof(rows, thread, "old") is None
    assert gate.proof(rows + rows, thread, nonce) != "pass"
    assert gate.proof(rows[:6] + rows[7:] + rows[6:7], thread, nonce) != "pass"
    changed = pair(thread, nonce, True)
    changed[3]["payload"]["output"][1]["text"] = "hook approval required"
    assert gate.proof(changed, thread, nonce) == "review-required"
    assert gate.proof(rows[:4] + rows[3:], thread, nonce) != "pass"
    assert gate.proof(rows[:2] + [record("response_item", "message", role="assistant",
        content=[dict(text=gate.BLOCKED + nonce)])] + rows[-1:], thread, nonce) != "pass"
    print("PASS: failed, missing, stale, duplicate and prose-only evidence 14/14")
    job = dict(id="worker", pane_id="%9", pid="17", parent_id="parent", parent_pane="%4",
               home=str(home), session_id=nonce)
    bound = f"0|17|worker|codex|parent|%4|{nonce}"
    for label in ("Hooks need review", "plugin contents changed; hook approval required",
                  "2. Trust all and continue"):
        with mock.patch.object(subprocess, "check_output", side_effect=[bound, label]):
            assert gate.check(job, nonce) == "review-required"
    with mock.patch.object(subprocess, "check_output", return_value=bound.replace("17", "18")):
        assert gate.check(job, nonce) == "changed-pane"
    with mock.patch.object(gate, "pane_check", return_value=None):
        assert gate.check(job, nonce, .001) == "timeout"
        path = write_rollout(home, thread, nonce)
        assert gate.check(job, nonce) == thread + " " + nonce
        with mock.patch.object(gate, "queue") as queue:
            assert gate.check(job, str(uuid.uuid4()), .05) == "timeout"
            queue.assert_called_once()
            assert queue.call_args.args[2] != gate.prompt(nonce)
        pending = str(home / "pending")
        Path(pending).touch()
        job["seed"] = "synthetic"
        with mock.patch.object(gate, "queue") as queue:
            for args in ((thread, "stale"), ("foreign", nonce)):
                try:
                    gate.deliver(job, pending, *args)
                except ValueError:
                    pass
                else:
                    raise AssertionError("unbound delivery")
            queue.assert_not_called()
            gate.deliver(job, pending, thread, nonce)
            queue.assert_called_once_with(job, thread, job["seed"])
            assert not Path(pending).exists() and Path(pending + ".sending").exists()
        print("PASS: revalidate the challenge and thread before a single enqueue 3/3")
        path.write_text(path.read_text()[:-3])
        assert gate.observe(path, thread, nonce) is None
        write_rollout(home, str(uuid.uuid4()), nonce)
        try:
            gate.find_thread(home, nonce)
        except ValueError:
            pass
        else:
            raise AssertionError("ambiguous lookup accepted")
    print("PASS: review, identity, expiry, retry, torn and duplicate rollouts 9/9")


if __name__ == "__main__":
    if sys.argv[1:] and sys.argv[1] in ("--record", "--retry"):
        # The private tmux portable test uses the same shape as the decision tests.
        assert os.environ["FORMATION_TEST_FIXTURE"] == "1"
        home = Path(os.environ["CODEX_HOME"])
        if sys.argv[1] == "--record":
            sid = os.environ["FORMATION_SESSION_ID"]
            assert sys.argv[2] == gate.prompt(sid)
            write_rollout(home, str(uuid.uuid4()), sid, os.environ["FORMATION_SELF"] != "probe-retry")
        else:
            thread = str(uuid.UUID(sys.argv[3]))
            nonce = str(uuid.UUID(sys.argv[2].split()[3].rstrip(".")))
            assert sys.argv[2] == gate.prompt(nonce)
            with (home / "sessions" / f"rollout-fixture-{thread}.jsonl").open("a") as f:
                for row in pair(thread, nonce):
                    f.write(json.dumps(row) + "\n")
    else:
        with tempfile.TemporaryDirectory() as tmp:
            os.environ.update(FORMATION_TEST_FIXTURE="1", FORMATION_HOME=tmp)
            controls(Path(tmp).resolve())
