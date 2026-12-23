"""Claude Code 2.1.352 task delivery shapes (#539). No CLI, account or real keys."""
import hashlib
import hmac
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

import pytest

HOOKS = Path(__file__).resolve().parents[1] / "hooks"
SCRIPT = "credential_notification_scrub.py"
VALUE = "aB2" * 12  # synthetic, like test_scrub_deferred.py
TEXT = "SERVICE_" + "TOKEN=" + VALUE
STATE = Path(".claude/state/credential_scrub")


def notification(text, busy=False):
    prompt = ("<task-notification>\n<task-id>t</task-id>\n<tool-use-id>launch</tool-use-id>\n"
              f"<event>{text}</event>\n</task-notification>")
    wrapped = f"<system-reminder>\nTask update\n{prompt}\n</system-reminder>"
    yield {"type": "queue-operation", "operation": "enqueue", "content": prompt}
    if busy:
        yield {"type": "queue-operation", "operation": "remove", "content": prompt}
        yield {"type": "attachment", "attachment": {"prompt": prompt},
               "rendered": [{"content": wrapped}], "renderedInHumanTurn": [{"content": wrapped}]}
    else:
        yield {"type": "user", "message": {"role": "user", "content": prompt}}
    yield {"type": "api-request-blob", "message": {"role": "user", "content": [
        {"type": "text", "text": wrapped}]}}


def lines(rows):
    return "".join(json.dumps(row) + "\n" for row in rows)


def install_manifest(home, value, algorithm="sha256-hmac"):
    state = home / STATE
    (state / "manifest").mkdir(parents=True)
    salt = bytes(range(32))
    (state / "salt.bin").write_bytes(salt)
    (state / "manifest/test.scrub.json").write_text(json.dumps({
        "format_version": 1, "algorithm": algorithm,
        "entries": [{"key": "TEST_KEY", "byte_length": len(value),
                     "hmac": hmac.new(salt, value.encode(), hashlib.sha256).hexdigest()}]}))


@pytest.fixture
def session(tmp_path):
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    # Exercise both real detectors and writers without detached incident reporting.
    for name in (SCRIPT, "credential_scrub.sh", "credential_scrub.py", "credential_value_scrub.sh",
                 "credential_value_scrub.py", "credential_patterns.sh", "lib.sh", "hook_compat.py"):
        shutil.copyfile(HOOKS / name, hooks / name)
    path = tmp_path / "session.jsonl"
    path.touch()

    def run(event="Stop", *, host="claude", **fields):
        payload = dict(session_id="session", transcript_path=str(path), hook_event_name=event)
        payload.update(fields)
        result = subprocess.run([sys.executable, hooks / SCRIPT], input=json.dumps(payload),
                                env={"HOME": str(tmp_path), "PATH": os.environ["PATH"], "HARNESS_CHASSIS": host},
                                text=True, capture_output=True, timeout=30, check=True)
        assert not result.stderr and VALUE not in result.stdout
        return json.loads(result.stdout or "{}")

    return path, run


def test_registration():
    groups = json.loads((HOOKS / "hooks.json").read_text())["hooks"]
    assert [(event, block.get("matcher")) for event, blocks in groups.items()
            for block in blocks for hook in block["hooks"] if SCRIPT in hook["command"]] == [
                ("Stop", None), ("SessionEnd", None), ("PostToolUse", "Read")]


@pytest.mark.parametrize("busy", [False, True])
@pytest.mark.parametrize("text", [TEXT, VALUE, "build complete"])
def test_all_copies(session, tmp_path, busy, text):
    path, run = session
    if text == VALUE:  # manifest only, no assignment label
        install_manifest(tmp_path, VALUE)
    original = lines(notification(text, busy))
    path.write_text(original)
    before = path.stat()
    output = run()
    after = path.read_text()
    assert (before.st_ino, before.st_size) == (path.stat().st_ino, path.stat().st_size)
    if VALUE in text:
        assert set(output) == {"systemMessage"}
        assert VALUE not in after and after.count("<REDACTED>") == (6 if busy else 3)
        assert list(map(json.loads, after.splitlines())) == list(notification(text.replace(VALUE, "<REDACTED>"), busy))
    else:
        assert not output and after == original and path.stat().st_mtime_ns == before.st_mtime_ns
    assert not run("SessionEnd")
    assert path.read_text() == after
    assert all(VALUE not in f.read_text() for f in (tmp_path / STATE / "notifications").iterdir())


def test_detectors_are_independent_and_retry(session, tmp_path):
    path, run = session
    known = "qA8" * 12
    install_manifest(tmp_path, known)
    original = lines(notification(TEXT + "\n" + known))
    script = tmp_path / "hooks/credential_value_scrub.sh"
    moved = script.rename(script.with_suffix(".disabled"))
    path.write_text(original)
    message = run()["systemMessage"]
    assert "failed" in message and known not in message
    assert known not in path.read_text() and VALUE in path.read_text()
    moved.rename(script)
    assert "systemMessage" in run() and VALUE not in path.read_text()
    with path.open("a") as stream:
        stream.write(original)
    assert "systemMessage" in run()
    assert known not in path.read_text() and VALUE not in path.read_text()
    assert path.read_text().count("<REDACTED>") == 12


def test_skipped_scan_warns_once_per_new_batch(session, tmp_path):
    path, run = session
    install_manifest(tmp_path, VALUE, algorithm="blake3-keyed")
    (tmp_path / "hooks/blake3.py").write_text("raise ImportError\n")
    original = lines(notification("build complete"))
    path.write_text(original)
    assert "Scan SKIPPED" in run()["systemMessage"]
    assert not run() and not run("SessionEnd")
    assert path.read_text() == original
    with path.open("a") as writer:
        writer.write(original)
    assert "Scan SKIPPED" in run()["systemMessage"]
    assert not run()


def test_skip_status_stays_private_to_the_swept_transcript(session, tmp_path):
    path, _ = session
    install_manifest(tmp_path, VALUE, algorithm="blake3-keyed")
    (tmp_path / "hooks/blake3.py").write_text("raise ImportError\n")
    payload = dict(session_id="session", transcript_path=str(path), hook_event_name="PostToolUse",
                   tool_name="Bash", tool_response={"stdout": "build complete"})
    env = dict(HOME=str(tmp_path), PATH=os.environ["PATH"], HARNESS_CHASSIS="claude",
               HARNESS_NOTIFICATION_SWEEP=str(tmp_path / "another.jsonl"))
    result = subprocess.run(["bash", tmp_path / "hooks/credential_scrub.sh"], input=json.dumps(payload),
                            env=env, text=True, capture_output=True, timeout=30, check=True)
    output = json.loads(result.stdout)
    assert set(output) == {"hookSpecificOutput"}
    assert "Scan SKIPPED" in output["hookSpecificOutput"]["additionalContext"]


@pytest.mark.parametrize("text", [TEXT, VALUE])
def test_complete_event_before_partial_tail(session, tmp_path, text):
    path, run = session
    if text == VALUE:
        install_manifest(tmp_path, VALUE)
    record = lines([next(notification(text))])
    cut = record.index(VALUE) + (22 if text == TEXT else len(VALUE))
    with path.open("a") as writer:
        writer.write(record + record[:cut])
        writer.flush()
        # The manifest writer converts its path to a Path before rewriting.
        sweep = {"transcript_path": f"{path.parent}/./{path.name}"}
        assert "systemMessage" in run(**sweep)
        first, tail = path.read_text().split("\n")
        assert VALUE not in first and "<REDACTED>" in first
        assert tail == record[:cut]
        assert not run(**sweep)
        cursor, = (tmp_path / STATE / "notifications").iterdir()
        assert int(cursor.read_bytes().split()[1]) == len(record)
        writer.write(record[cut:])
        writer.flush()
        assert "systemMessage" in run("SessionEnd", **sweep)
    expected = next(notification(text.replace(VALUE, "<REDACTED>")))
    assert list(map(json.loads, path.read_text().splitlines())) == [expected, expected]


def test_late_copies_and_partial_tail(session):
    path, run = session
    rows = list(notification(TEXT, busy=True))
    with path.open("a") as writer:
        for row in (rows[0], rows[2], rows[-1]):
            data = lines([row])
            cut = data.index(VALUE) + 18
            writer.write(data[:cut])
            writer.flush()
            assert not run()
            assert path.read_text().endswith(data[:cut])
            writer.write(data[cut:])
            writer.flush()
            assert "systemMessage" in run("SessionEnd")
            assert VALUE not in path.read_text()
            assert not run()
    assert path.read_text().count("<REDACTED>") == 5


def test_session_end_handles_an_isolated_user_row(session):
    path, run = session
    path.write_text(lines([list(notification(TEXT))[1]]).rstrip())
    assert "systemMessage" in run("SessionEnd")
    assert VALUE not in path.read_text()
    assert not run()


def test_ignore_unrelated_turns_and_other_hosts(session):
    path, run = session
    event = next(notification(TEXT))["content"]
    original = lines([{"type": "assistant", "message": {"content": event}},
                      {"type": "user", "message": {"content": "Explain " + event}},
                      {"type": "user", "message": {"content": [{"type": "tool_result", "content": event}]},
                       "toolUseResult": {"file": {"content": event}}},
                      {"type": "queue-operation", "content": "<task-notification>done</task-notification>"}])
    path.write_text(original)
    assert not run() and path.read_text() == original
    path.write_text(lines(notification(TEXT)))
    assert not run(host="codex") and VALUE in path.read_text()
    assert not run("UserPromptSubmit") and VALUE in path.read_text()
    assert "systemMessage" in run() and VALUE not in path.read_text()


def test_rotation_and_unavailable_cursor(session, tmp_path):
    path, run = session
    path.write_text(lines(notification("x" * 240)))
    assert not run()
    path.rename(tmp_path / "old")
    path.write_text(lines(notification(TEXT + " " * 300)))
    assert "systemMessage" in run() and VALUE not in path.read_text()
    cursor, = (tmp_path / STATE / "notifications").iterdir()
    target = tmp_path / "unrelated"
    target.write_text("untouched")
    cursor.unlink()
    cursor.symlink_to(target)
    path.write_text(lines(notification(TEXT)))
    assert "systemMessage" in run() and VALUE not in path.read_text()
    assert target.read_text() == "untouched"


@pytest.mark.parametrize("name,text", [
    ("/work/session/tasks/t.output", TEXT), ("/work/session/tasks/t.output", "ordinary"),
    ("/work/session/t.output", TEXT), ("/work/different/tasks/t.output", TEXT),
    ("/work/session/tasks/t.output.txt", TEXT), ("/work/session/tasks/sub/t.output", TEXT),
    ("session/tasks/t.output", TEXT), ("/work/../session/tasks/t.output", TEXT)])
def test_deferred_read_only_for_this_sessions_task_output(session, tmp_path, name, text):
    path, run = session
    response = {"type": "text", "file": {"filePath": name, "content": text}}
    result = run("PostToolUse", tool_name="Read", tool_use_id="read-id",
                 tool_input={"file_path": name}, tool_response=response)
    row = {"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": "read-id", "content": text}]}, "toolUseResult": response}
    original = lines([row])
    path.write_text(original)
    if name == "/work/session/tasks/t.output" and text == TEXT:
        context = result["hookSpecificOutput"]
        assert context["hookEventName"] == "PostToolUse" and "background pass" in context["additionalContext"]
        state, = (tmp_path / STATE / "deferred").iterdir()
        deadline = time.monotonic() + 10
        while not state.read_text() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert state.read_text() == "done"
        assert VALUE not in path.read_text() and path.read_text().count("<REDACTED>") == 2
    else:
        assert not result and not run() and path.read_text() == original
