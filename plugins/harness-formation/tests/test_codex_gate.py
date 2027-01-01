#!/usr/bin/env python3
"""Synthetic Codex rollout controls. No prompts, results or mailbox text are logged."""

import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
from unittest import TestCase
from unittest import mock
import uuid

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "lib"))
import codex_gate as gate
import remote_codex_gate as remote


def record(kind, event, **fields):
    return {"type": kind, "payload": {"type": event, **fields}}


def pair(thread, nonce, custom=False, recorded_shell="/bin/bash"):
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
                status="completed", command=[recorded_shell, "-c", cmd], exit_code=0,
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


def queue_controls(home, job, thread, nonce):
    pending = home / "pending"
    sending = home / "pending.sending"
    registry = home / "registry.jsonl"
    brief = home / "brief"
    brief.write_text("fixture")
    fake = home / "codex"
    fake.write_text("""#!/bin/bash
set -eu
if [[ "$*" == 'plugin marketplace list --json' ]]; then
  echo '{"marketplaces":[]}'
  exit 0
fi
[[ "$#" == 5 && "$1" == queue && "$2" == --thread && "$3" == "$TEST_THREAD" &&
   "$4" == --message && "$5" == synthetic && -e "$HOME/pending.sending" ]] || exit 1
echo queued >>"$HOME/attempts"
if [[ -e "$HOME/hang" ]]; then exec sleep 15; fi
""")
    fake.chmod(0o700)
    plugins = home / "plugins"
    (plugins / "cache").mkdir(parents=True)
    (plugins / "harness-local-inventory.json").write_text("[]")
    deploy = home / ".local/state/harness/codex-deploy.lock"
    deploy.parent.mkdir(parents=True, exist_ok=True)
    job.update(seed="synthetic", briefing=str(brief), task="fixture", goal="test",
               digest=hashlib.sha256(brief.read_bytes()).hexdigest(),
               launcher=str(HERE.parents[1] / "harness-core/bin/codex-cache-safe"))
    row = {k: job[k] for k in ("id", "pane_id", "session_id", "parent_id", "parent_pane")}
    row.update(cli="codex", briefing="")
    registry.write_text(json.dumps(row) + "\n")
    pending.write_text(json.dumps(job))
    args = job, str(pending), thread, nonce
    attempts = home / "attempts"

    def held():
        assert pending.is_file() and not sending.exists() and not attempts.exists()
        assert json.loads(registry.read_text()) == row

    raises = TestCase().assertRaises
    with mock.patch.dict(os.environ, HOME=str(home), CODEX_REAL_BIN=str(fake), TEST_THREAD=thread,
                         CODEX_CACHE_SAFE_CHECK_ONLY="0", CODEX_CACHE_SAFE_TIMEOUT_SECONDS="30"):
        assert gate.preflight_timeout() >= 30 + 2 * 32
        with mock.patch.dict(os.environ, CODEX_CACHE_SAFE_TIMEOUT_SECONDS="90"):
            assert gate.preflight_timeout() >= 30 + 2 * 92
        with mock.patch.dict(os.environ, CODEX_CACHE_SAFE_TIMEOUT_SECONDS="0"), raises(gate.QueueRefused):
            gate.preflight_timeout()
        for wrong in ((thread, "stale"), (str(uuid.uuid4()), nonce)):
            with raises(ValueError):
                gate.deliver(job, str(pending), *wrong)
            held()
        with deploy.open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with raises(gate.QueueRefused):
                gate.deliver(*args)
            held()
        with mock.patch.dict(os.environ, CODEX_CACHE_SAFE_CHECK_ONLY="1"):
            with raises(gate.QueueRefused):
                gate.deliver(*args)
            held()
        with mock.patch.object(gate, "pane_check", side_effect=lambda _: fake.chmod(0o600)):
            with raises(gate.QueueRefused):
                gate.deliver(*args)
            held()
            fake.chmod(0o700)
        print("PASS: stale challenge, wrong thread, deploy refusal, no handshake and failed exec stay pending 5/5")
        original = registry.read_text()
        for changed in (json.dumps(dict(row, parent_id="new")), original * 2):
            registry.write_text(changed)
            with raises(ValueError):
                gate.deliver(*args)
            assert pending.exists() and not sending.exists() and not attempts.exists()
            assert registry.read_text() == changed
        registry.write_text(original)
        print("PASS: changed and ambiguous registrations stay pending 2/2")
        with (plugins / "cache/.harness-generation.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with mock.patch.object(gate, "preflight_timeout", return_value=.2), raises(gate.QueueRefused):
                gate.deliver(*args)
            held()
            # Cross the old five-second limit. Other workers can still register during preflight.
            other = '{"id": "peer", "pane_id": "%8"}\n'

            def unlock():
                try:
                    held()
                    with (home / "registry.lock").open("a") as writer:
                        fcntl.flock(writer, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        with registry.open("a") as output:
                            output.write(other)
                finally:
                    fcntl.flock(lock, fcntl.LOCK_UN)

            timer = threading.Timer(6, unlock)
            timer.start()
            try:
                gate.deliver(*args)
            finally:
                timer.join()
        assert not pending.exists() and not sending.exists() and attempts.read_text() == "queued\n"
        updated, peer = registry.read_text().splitlines(keepends=True)
        assert json.loads(updated) == dict(row, briefing=str(brief), task="fixture", goal="test")
        assert peer == other
        print("PASS: preflight budgets, lock timeout, six-second wait, concurrent writer and single enqueue 7/7")
        pending.write_text(json.dumps(job))
        registry.write_text(original)
        (home / "hang").touch()
        with raises(subprocess.TimeoutExpired):
            gate.deliver(*args)
        assert not pending.exists() and sending.exists() and attempts.read_text() == "queued\nqueued\n"
        assert registry.read_text() == original
        print("PASS: queue timeout after accepting the message prevents replay 1/1")


def controls(home):
    seed, body = b"seed", "本文\n".encode()
    digest = hashlib.sha256(body).hexdigest().encode()
    frame = b"FORMATION-CODEX 1\nbound\nlen=4\nblen=7\nsha256=" + digest + b"\n\n" + seed + body

    def receive(data):
        with mock.patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(data))):
            return remote.read_delivery("bound")

    assert receive(frame) == ("seed", body)
    invalid = (frame.replace(b"bound", b"foreign"), frame.replace(b"len=4", b"len=4\nlen=4"),
               frame.replace(b"seed", b"s\0ed"), frame[:-1], frame + b"x", frame[:-1] + b"x",
               frame.replace(b"len=4", b"len=0"), frame.replace(b"blen=7", b"blen=0"))
    for data in invalid:
        with TestCase().assertRaises(ValueError):
            receive(data)
    print(f"PASS: remote briefing frame 1/1, rejected invalid frames {len(invalid)}/{len(invalid)}")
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
    allow = gate.commands(nonce)[1]
    for shell in ("/bin/bash", "/opt/homebrew/bin/bash"):
        for custom in (False, True):
            rows = pair(thread, nonce, custom, shell)
            assert gate.proof(rows, thread, nonce) == "pass", (shell, custom)
            for key, value in (("exit_code", 1), ("status", "failed"), ("aggregated_output", "stale"),
                               ("command", [shell, "-c", gate.commands("stale")[1]]),
                               ("command", [shell, "-c", f"echo -n '{nonce}'"]),
                               ("command", [shell, "-lc", allow]),
                               ("command", [shell, "-c", allow, "extra"])):
                changed = pair(thread, nonce, custom, shell)
                changed[5]["payload"]["item"][key] = value
                assert gate.proof(changed, thread, nonce) == "DENY=pass ALLOW=fail", (shell, custom, key)
        print(f"PASS: {shell} native and code mode 2/2, invalid ALLOW evidence held 14/14")
    for expected in ("DENY=pass ALLOW=fail", "DENY=fail ALLOW=fail"):
        changed = pair(thread, nonce, True)
        for i in ([6] if expected.startswith("DENY=pass") else [3, 6]):
            changed[i]["payload"]["output"] = [
                dict(type="input_text", text="Script failed"),
                dict(type="input_text", text="Command blocked by PreToolUse hook: guard timed out")]
        assert gate.proof(changed, thread, nonce) == expected
    print("PASS: code mode ALLOW denial and guard failures 2/2")
    accepted = 0
    for suffix in ("\n",):
        changed = pair(thread, nonce, True)
        for i in (2, 4):
            changed[i]["payload"]["input"] += suffix
        assert gate.proof(changed, thread, nonce) == "pass", repr(suffix)
        accepted += 1
    refused = 0
    for suffix in ("\n\n", " \n", "\r\n", "\ntext(1)"):
        changed = pair(thread, nonce, True)
        changed[2]["payload"]["input"] += suffix
        assert gate.proof(changed, thread, nonce) == "unexpected-call", repr(suffix)
        refused += 1
    call = gate.code(gate.DENY).removeprefix("text(").removesuffix(")")
    for value in (None, ["text"], {"input": "text"}, f"const r = {call};\ntext(r);"):
        changed = pair(thread, nonce, True)
        changed[2]["payload"]["input"] = value
        assert gate.proof(changed, thread, nonce) == "unexpected-call", repr(value)
        refused += 1
    print(f"PASS: code mode line break accepted {accepted}/1, other inputs refused {refused}/8")
    refused = 0
    for suffix in ("\n", "\n\n", " ", "\r\n"):
        changed = pair(thread, nonce)
        args = json.loads(changed[2]["payload"]["arguments"])
        args["cmd"] += suffix
        changed[2]["payload"]["arguments"] = json.dumps(args)
        assert gate.proof(changed, thread, nonce) == "unexpected-call", repr(suffix)
        refused += 1
    print(f"PASS: native call form keeps the exact command, suffixes refused {refused}/4")
    rows = pair(thread, nonce)
    for position, key, invalid in [
        (1, "thread_id", "foreign"), (1, "turn_id", "wrong"),
        (2, "name", "echo"), (2, "arguments", '{"cmd":"true"}'),
        (2, "arguments", json.dumps(dict(cmd=gate.DENY, shell="/bin/zsh", login=True))),
        (3, "type", "custom_tool_call_output"),
        (3, "output", "permission denied"), (3, "output", "hook timed out"),
        (3, "output", "Process exited with code 0\nOutput:\n" + gate.BLOCKED),
        (4, "arguments", json.dumps(dict(cmd=allow, shell="/opt/homebrew/bin/bash", login=False))),
        (4, "call_id", "d"), (5, "turn_id", "wrong"), (6, "call_id", "other"),
        (6, "output", "Process exited with code 1\nOutput:\n" + nonce),
        (7, "turn_id", "wrong"), (7, "type", "turn_aborted")
    ]:
        changed = pair(thread, nonce)
        changed[position]["payload"][key] = invalid
        assert gate.proof(changed, thread, nonce) != "pass", (position, key)
    print("PASS: mismatched binding, call, result or turn 16/16")
    for key, value in (("id", "other"), ("command", ["/bin/zsh", "-c", allow]),
                       ("command", ["/bin/notbash", "-c", allow]),
                       ("command", ["relative/bash", "-c", allow])):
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
    print("PASS: failed, missing, stale, duplicate and prose-only evidence 13/13")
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
        with mock.patch.object(gate, "ready_queue"), mock.patch.object(gate, "enqueue") as queue:
            assert gate.check(job, str(uuid.uuid4()), .05) == "timeout"
            queue.assert_called_once()
            assert queue.call_args.args[1] != gate.prompt(nonce)
        queue_controls(home, job, thread, nonce)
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


def remote_record(home, prompt, sid):
    assert prompt == gate.prompt(sid)
    worker = os.environ["FORMATION_SELF"]
    thread = str(uuid.uuid4())
    path = write_rollout(home, thread, sid, denied=worker != "disabled")
    rows = list(map(json.loads, path.read_text().splitlines()))
    if worker == "untrusted":
        rows[4]["payload"]["output"] = "plugin contents changed; hook approval required PRIVATE-ROLLOUT"
    elif worker == "broken-allow":
        rows[6]["payload"]["item"]["aggregated_output"] = "PRIVATE-ROLLOUT"
    elif worker == "duplicate":
        rows.insert(4, rows[4])
    elif worker == "wrong-turn":
        rows[6]["payload"]["turn_id"] = "other"
    elif worker == "stale":
        rows[1:] = pair(thread, str(uuid.uuid4()))
    elif worker == "missing-result":
        del rows[4]
    elif worker == "incomplete":
        rows.pop()
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    print(thread)


if __name__ == "__main__":
    if sys.argv[1:] and sys.argv[1] in ("--record", "--retry", "--remote"):
        # The private tmux portable test uses the same shape as the decision tests.
        assert os.environ["FORMATION_TEST_FIXTURE"] == "1"
        home = Path(os.environ["CODEX_HOME"])
        if sys.argv[1] == "--remote":
            remote_record(home, *sys.argv[2:])
        elif sys.argv[1] == "--record":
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
